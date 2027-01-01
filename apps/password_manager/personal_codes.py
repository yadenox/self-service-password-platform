import re
import secrets

from django.utils.translation import gettext
from django.conf import settings
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from apps.password_manager.branding import employee_site_title
from apps.control.models import PersonalRecoveryCodeSet
from apps.password_manager.factors import (
    FactorError, _digest, _directory_value, _grant, _key, _scope, _totp_identity_lock, _totp_records, _totp_time_step,
    recovery_method_enabled,
)
from apps.password_manager.security_notifications import notify_security_change
from utils.audit_logger import get_audit_logger
from utils.config import get_config
from utils.config.realms import current_realm
from utils.logger_factory import get_logger
from utils.rate_limiter import RateLimiter, cache_supports_atomic_operations


logger = get_logger(__name__)
audit_logger = get_audit_logger()
CODE_COUNT = 8
_CODE_PATTERN = re.compile(r'[0-9A-F]{20}\Z')


def personal_codes_enabled():
    return getattr(settings, 'CONTROL_ENABLED', False) and recovery_method_enabled('recovery_code')


def _code_sets(identity):
    return PersonalRecoveryCodeSet.objects.filter(realm=identity['realm'], stable_id=identity['stable_id'])


def has_personal_codes(identity):
    return personal_codes_enabled() and _code_sets(identity).exclude(code_digests=[]).exists()


def _code_digest(identity, code):
    return _digest('personal-recovery-code', [*_scope(identity), code])


def _rate_limit(identity, action):
    if not cache_supports_atomic_operations():
        raise FactorError('FACTOR_UNAVAILABLE', gettext('暂时无法管理备用恢复码，请稍后重试。'))
    limiter = RateLimiter()
    limiter.enabled = True
    allowed, _, wait = limiter.check_rate_limit(
        _key(f'personal-code-{action}', _scope(identity)), max_attempts=5, window_seconds=300,
    )
    if not allowed:
        raise FactorError('RATE_LIMIT_EXCEEDED', gettext('请求过于频繁，请在 %(wait)s 秒后再试。') % {'wait': wait})


def _regenerate_codes(identity, totp_code):
    codes = {secrets.token_hex(10).upper() for _ in range(CODE_COUNT)}
    if len(codes) != CODE_COUNT:
        raise FactorError('FACTOR_UNAVAILABLE', gettext('暂时无法生成备用恢复码，请稍后重试。'))
    codes = sorted(codes)
    with _totp_identity_lock(identity):
        records = _totp_records(identity)
        enrollment = records.first()
        if enrollment is not None:
            if not totp_code:
                raise FactorError('TOTP_CODE_REQUIRED', gettext('请填写验证器动态码。'))
            step = _totp_time_step(identity, enrollment.encrypted_secret, totp_code)
            if records.filter(pk=enrollment.pk, last_time_step__lt=step).update(last_time_step=step) != 1:
                raise FactorError('TOTP_CODE_REUSED', gettext('动态口令已使用，请等待下一个口令。'))
        PersonalRecoveryCodeSet.objects.update_or_create(
            realm=identity['realm'], stable_id=identity['stable_id'],
            defaults={'code_digests': [_code_digest(identity, code) for code in codes]},
        )
    return ['-'.join(code[start:start + 4] for start in range(0, len(code), 4)) for code in codes]


def verify_personal_code(realm, stable_id, code):
    """Consume a personal recovery code for the caller's verified directory target."""
    if not isinstance(code, str) or not stable_id or realm != current_realm() or not personal_codes_enabled():
        return False
    identity = {'realm': realm, 'stable_id': stable_id}
    try:
        _rate_limit(identity, 'verify')
        submitted = code.strip().replace('-', '').upper()
        if not _CODE_PATTERN.fullmatch(submitted):
            return False
        digest = _code_digest(identity, submitted)
        records = _code_sets(identity)
        for _ in range(CODE_COUNT):
            record = records.first()
            if not record or digest not in record.code_digests:
                return False
            remaining = [item for item in record.code_digests if item != digest]
            # Match the current set so concurrent use or regeneration cannot restore a spent code.
            if records.filter(pk=record.pk, code_digests=record.code_digests).update(code_digests=remaining) == 1:
                return True
    except FactorError:
        return False
    except Exception:
        logger.warning('个人恢复码验证暂不可用')
    return False


@never_cache
@require_http_methods(['GET', 'POST'])
@csrf_protect
@sensitive_post_parameters('password', 'code', 'totp_code')
def personal_recovery_codes(request):
    if not personal_codes_enabled():
        raise Http404

    template = 'personal_codes.html'
    context = {'global_title': employee_site_title()}
    try:
        grant = _grant(request, form=request.method == 'POST', permission='manage_factors')
    except FactorError as error:
        return render(request, template, {**context, 'error': str(error)}, status=403)

    context.update(username=grant['username'], code=grant['code'])
    status = 200
    try:
        context['totp_required'] = _totp_records(grant).exists()
        if request.method == 'POST':
            _rate_limit(grant, 'generate')
            password = request.POST.get('password', '')
            if not password or not _directory_value(grant, password=password):
                raise FactorError('INVALID_CREDENTIALS', gettext('当前密码验证未通过。'))
            _grant(request, form=True, permission='manage_factors')
            context['codes'] = _regenerate_codes(grant, request.POST.get('totp_code', '').strip())
            context['available_codes'] = len(context['codes'])
        else:
            digests = _code_sets(grant).values_list('code_digests', flat=True).first()
            context['available_codes'] = len(digests or [])
    except FactorError as error:
        if error.code == 'TOTP_CODE_REQUIRED':
            context['totp_required'] = True
        context['error'] = str(error)
        status = {'AUTH_EXPIRED': 403, 'RATE_LIMIT_EXCEEDED': 429}.get(error.code, 400)
    except Exception:
        logger.warning('个人恢复码管理暂不可用')
        context['error'] = gettext('暂时无法管理备用恢复码，请稍后重试。')
        status = 503
    if 'codes' in context:
        try:
            audit_logger.log_recovery_event(
                'codes_generate', 'success', realm=grant['realm'], username=grant['username'],
                stable_id=grant['stable_id'], method='recovery_code',
            )
        except Exception:
            logger.warning('无法记录个人恢复码签发事件')
        notify_security_change(grant, 'recovery_codes_generated')
    return render(request, template, context, status=status)
