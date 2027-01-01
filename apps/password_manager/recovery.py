from contextlib import contextmanager
from math import ceil
import secrets
import time
from urllib.parse import urlencode

from django.utils.translation import gettext, gettext_lazy
from django.core.cache import cache
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from apps.password_manager.branding import employee_site_title
from utils.audit_logger import get_audit_logger
from utils.config import get_config
from utils.config.realms import REALM_SESSION_KEY, current_realm, enabled_providers, realm_names
from utils.ldap.adapter import LDAPAdapter
from utils.ldap.errors import LDAPException
from utils.ldap.factory import LDAPFactory
from utils.logger_factory import get_logger
from utils.rate_limiter import RateLimiter, cache_supports_atomic_operations

from .directory_policy import UNSUPPORTED_MESSAGE, operation_supported
from .navigation import employee_realm_label
from .oauth_entry import visible_login_providers
from .recovery_methods import METHOD_LABELS, begin_method, recovery_groups, verify_method
from .response_handler import SessionManager
from .service import employee_provider_label, login_label, ordered_methods


logger = get_logger(__name__)
OPERATIONS = {'reset': (gettext_lazy('找回密码'), 'resetPassword'), 'unlock': (gettext_lazy('解锁账号'), 'unlockAccount')}
CHALLENGE_TTL = 600
START_LIMITS = (20, 5, 4)
VERIFY_LIMITS = (60, 12, 12)
RETRY = gettext_lazy('暂时无法继续验证，请重试或联系 IT 服务台。')
EXPIRED = gettext_lazy('本次验证已失效，请重新开始。')
INVALID = gettext_lazy('验证未通过，请核对后重试。')


class RecoveryUnavailable(Exception):
    pass


def _url(view, **params):
    path = reverse(view)
    return f'{path}?{urlencode(params)}' if params else path


def _key(kind, *identifiers):
    digest = salted_hmac('sspp.recovery', '\0'.join(identifiers), algorithm='sha256').hexdigest()
    return f'recovery:v1:{kind}:{digest}'


def _remaining(challenge):
    remaining = challenge['expires_at'] - time.time()
    if remaining <= 0:
        raise RecoveryUnavailable
    return ceil(remaining)


def _rate_allowed(request, username, *, verifying=False):
    limiter = RateLimiter()
    limiter.enabled = True
    action = 'verify' if verifying else 'start'
    scopes = (
        ('ip', SessionManager.get_client_ip(request)),
        ('account', current_realm(), username.casefold()),
        ('browser', request.session.session_key),
    )
    limits = VERIFY_LIMITS if verifying else START_LIMITS
    for scope, limit in zip(scopes, limits):
        if not limiter.check_rate_limit(_key(action, *scope), limit, CHALLENGE_TTL)[0]:
            return False
    return True


@contextmanager
def _browser_transaction(browser_key):
    key = _key('transaction', browser_key)
    owner = secrets.token_urlsafe(24)
    if not cache.add(key, owner, timeout=CHALLENGE_TTL + 60):
        raise RecoveryUnavailable
    try:
        yield
    finally:
        try:
            if cache.get(key) == owner:
                cache.delete(key)
        except Exception:
            logger.warning('账号找回流程状态暂不可用')


def _lookup(username):
    try:
        with LDAPFactory.create_adapter() as adapter:
            identity = adapter.resolve_identity(username)
        return {
            'realm': current_realm(),
            'username': identity['username'],
            'dn': identity['dn'],
            'stable_id': identity['stable_id'],
        }
    except LDAPException:
        return None


def _checked_identity(challenge):
    expected = challenge['identity']
    found = _lookup(expected['username'] if expected else challenge['account'])
    if (
        found and expected and found['realm'] == expected['realm']
        and found['stable_id'] == expected['stable_id']
        and found['username'].casefold() == expected['username'].casefold()
        and LDAPAdapter._dn_key(found['dn']) == LDAPAdapter._dn_key(expected['dn'])
    ):
        return found
    return None


def _read_challenge(browser_key):
    if not browser_key:
        return None
    challenge = cache.get(_key('flow', browser_key))
    if (
        not isinstance(challenge, dict) or challenge['expires_at'] <= time.time()
        or challenge['realm'] != current_realm()
        or not operation_supported(challenge['operation'])
        or challenge['methods'] not in recovery_groups(challenge['operation'])
        or challenge.get('mock_delivery', False) is not SessionManager.recovery_uses_mock(challenge['methods'])
    ):
        return None
    return challenge


def _method_options(challenge, *, identity):
    return {
        'method': challenge['methods'][challenge['index']],
        'identity': identity,
        'challenge_id': challenge['id'],
        'operation': challenge['operation'],
        'expires_at': challenge['expires_at'],
    }


def _prepare_step(request, challenge, identity, *, send=True):
    _remaining(challenge)
    challenge['step'] = secrets.token_urlsafe(24)
    method = challenge['methods'][challenge['index']]
    if send or method == 'passkey':
        try:
            options = begin_method(request, **_method_options(challenge, identity=identity))
            challenge['public'] = options if method == 'passkey' and isinstance(options, dict) else None
        except Exception:
            logger.warning('账号找回验证方法暂不可用')
            challenge['public'] = None


def _render(request, context, *, status):
    return render(request, 'recovery.html', {
        'global_title': employee_site_title(),
        **context,
    }, status=status)


def _landing(request, operation, *, message=None, status=200):
    label, next_view = OPERATIONS[operation]
    realm = current_realm()
    realms = realm_names()
    supported = operation_supported(operation)
    groups = recovery_groups(operation) if supported else ()
    enabled = enabled_providers() if supported else ()
    providers = visible_login_providers(request, enabled)
    return _render(request, {
        'operation_label': label,
        'office_only': bool(enabled and not providers),
        'directory_label': employee_realm_label(realm),
        'recover_url': _url('recover', operation=operation),
        'realm': realm,
        'realm_options': [
            {'label': employee_realm_label(name), 'url': _url('recover', operation=operation, realm=name)}
            for name in realms if name != realm
        ],
        'groups': [
            gettext('、').join(str(METHOD_LABELS[method]) for method in group)
            for group in groups
        ],
        'providers': ordered_methods([
            {'provider': provider, 'label': login_label(provider, employee_provider_label(provider)),
             'url': _url('auth', realm=realm, provider=provider, next=next_view)}
            for provider in providers
        ]),
        'message': message,
    }, status=status)


def _verification(request, challenge=None, *, message=None, status=200):
    if challenge is None:
        return _render(request, {
            'operation_label': gettext('验证身份'), 'message': message or EXPIRED, 'restart': True,
        }, status=status)
    method = challenge['methods'][challenge['index']]
    return _render(request, {
        'operation_label': OPERATIONS[challenge['operation']][0],
        'directory_label': employee_realm_label(challenge['realm']),
        'method': method,
        'method_label': METHOD_LABELS[method],
        'step': challenge['step'],
        'public_options': challenge['public'] if method == 'passkey' else None,
        'message': message,
        'restart_url': _url('recover', operation=challenge['operation']),
    }, status=status)


@require_GET
@never_cache
def forgot_password(request):
    if not operation_supported('reset'):
        return _landing(request, 'reset', message=UNSUPPORTED_MESSAGE, status=400)
    return _landing(request, 'reset')


@require_http_methods(['GET', 'POST'])
@csrf_protect
@never_cache
@sensitive_post_parameters('username')
def recover(request):
    operations = request.GET.getlist('operation') or ['reset']
    if len(operations) != 1 or operations[0] not in OPERATIONS:
        return _verification(request, status=400)
    operation = operations[0]
    if not operation_supported(operation):
        return _landing(request, operation, message=UNSUPPORTED_MESSAGE, status=400)
    if request.method == 'GET':
        return _landing(request, operation)

    groups = recovery_groups(operation)
    choice = request.POST.getlist('group')
    if not groups or len(choice) > 1 or (not choice and len(groups) != 1):
        return _landing(request, operation, message=RETRY, status=400)
    index = choice[0] if choice else '0'
    if index not in map(str, range(len(groups))):
        return _landing(request, operation, message=RETRY, status=400)
    names = request.POST.getlist('username')
    username = names[0].strip() if len(names) == 1 else ''
    if not username or len(username) > 100 or any(ord(character) < 32 for character in username):
        return _landing(request, operation, message=gettext('请输入有效的企业账号。'), status=400)
    try:
        if not cache_supports_atomic_operations():
            raise RecoveryUnavailable
        if not request.session.session_key:
            request.session.create()
        if not _rate_allowed(request, username):
            return _landing(request, operation, message=gettext('操作过于频繁，请稍后再试。'), status=429)
        browser = request.session.session_key
        with _browser_transaction(browser):
            methods = groups[int(index)]
            challenge = {
                'id': secrets.token_urlsafe(32),
                'realm': current_realm(),
                'operation': operation,
                'methods': methods,
                'mock_delivery': SessionManager.recovery_uses_mock(methods),
                'index': 0,
                'expires_at': time.time() + min(CHALLENGE_TTL, SessionManager.authorization_timeout()),
                'account': username,
                'identity': _lookup(username),
                'public': None,
            }
            _prepare_step(request, challenge, challenge['identity'])
            SessionManager.clear_session(request)
            request.session[REALM_SESSION_KEY] = challenge['realm']
            cache.set(_key('flow', browser), challenge, timeout=_remaining(challenge))
        get_audit_logger().log_recovery_event('challenge_start', 'requested', realm=current_realm())
        return redirect('verify')
    except Exception:
        logger.warning('无法开始账号找回流程')
        return _landing(request, operation, message=RETRY, status=503)


@require_http_methods(['GET', 'POST'])
@csrf_protect
@never_cache
@sensitive_post_parameters('response')
def verify(request):
    if any(key in request.GET or key in request.POST for key in ('realm', 'operation', 'username', 'method', 'group')):
        return _verification(request, status=400)
    try:
        if not cache_supports_atomic_operations():
            raise RecoveryUnavailable
        browser = request.session.session_key
        challenge = _read_challenge(browser)
        if request.method == 'GET' or challenge is None:
            return _verification(request, challenge)
        if not _rate_allowed(request, challenge['account'], verifying=True):
            return _verification(request, challenge, message=gettext('操作过于频繁，请稍后再试。'), status=429)
        with _browser_transaction(browser):
            current = _read_challenge(browser)
            step = request.POST.getlist('step')
            if (current is None or current['id'] != challenge['id']
                    or len(step) != 1 or not constant_time_compare(step[0], current['step'])):
                return _verification(request, message=EXPIRED, status=400)
            return _verify_step(request, browser, current)
    except Exception:
        logger.warning('无法继续账号找回流程')
        return _verification(request, message=RETRY, status=503)


def _verify_step(request, browser, challenge):
    response = request.POST.getlist('response')
    method = challenge['methods'][challenge['index']]
    max_length = 32768 if method == 'passkey' else 128
    value = response[0].strip() if len(response) == 1 else ''
    attempt = _key('proof', challenge['id'], challenge['step'])
    if not cache.add(attempt, True, timeout=_remaining(challenge)):
        return _verification(request, message=EXPIRED, status=400)
    identity = _checked_identity(challenge)
    _remaining(challenge)
    verified = False
    if (identity or method == 'passkey') and value and len(value) <= max_length:
        try:
            result = verify_method(request, response=value, **_method_options(challenge, identity=identity))
            verified = result is True and identity is not None
        except Exception:
            logger.warning('账号找回验证方法拒绝请求')
    get_audit_logger().log_recovery_event(
        'challenge_verify', 'success' if verified else 'failure', realm=challenge['realm'], method=method,
    )
    state_key = _key('flow', browser)
    if not verified:
        _prepare_step(request, challenge, identity, send=False)
        cache.set(state_key, challenge, timeout=_remaining(challenge))
        return _verification(request, challenge, message=INVALID)

    challenge['index'] += 1
    if challenge['index'] < len(challenge['methods']):
        _prepare_step(request, challenge, identity)
        cache.set(state_key, challenge, timeout=_remaining(challenge))
        return redirect('verify')

    identity = _checked_identity(challenge)
    if not identity:
        cache.delete(state_key)
        return _verification(request, message=EXPIRED, status=400)
    completed = _key('complete', challenge['id'])
    if not cache.add(completed, True, timeout=_remaining(challenge)) or not cache.delete(state_key):
        raise RecoveryUnavailable
    SessionManager.bind_recovery_identity(
        request, identity['username'], identity['stable_id'], challenge['operation'], list(challenge['methods']),
        mock_delivery=challenge.get('mock_delivery', False),
    )
    get_audit_logger().log_recovery_event('challenge_complete', 'success', realm=challenge['realm'])
    return redirect(OPERATIONS[challenge['operation']][1])
