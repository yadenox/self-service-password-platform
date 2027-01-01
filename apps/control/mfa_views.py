from django import forms
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods
from redis.exceptions import RedisError

from utils.audit_logger import AuditPersistenceError

from . import mfa
from .permissions import console_access, console_session
from .presentation import error_message
from .views import _credential_attempt_allowed


_FAILED = gettext_lazy('验证暂时不可用，请稍后再试。')
_DENIED = gettext_lazy('验证未通过，请核对后重试。')


class ActivationForm(forms.Form):
    activation_code = forms.CharField(max_length=43)


class VerificationForm(forms.Form):
    code = forms.CharField(max_length=64)


def _failure(request, template, *, user, status, error, wait=0, **context):
    mfa._audit('console_mfa_verify', 'denied' if status < 500 else 'failure', user, require_persistence=False)
    response = render(request, template, {'error': error, **context}, status=status)
    if wait:
        response['Retry-After'] = str(wait)
    return response


def _check_limit(request, template, user, **context):
    try:
        allowed, wait = _credential_attempt_allowed(request, 'mfa', user.pk)
    except (ValueError, RuntimeError, OSError, RedisError):
        return _failure(request, template, user=user, status=503, error=_FAILED, **context)
    if not allowed:
        return _failure(request, template, user=user, status=429, wait=wait,
                        error=gettext('验证次数过多，请稍后重试。'), **context)
    return None


def _enabled():
    if not mfa.console_mfa_required():
        raise Http404


@sensitive_post_parameters()
@console_session
@require_http_methods(('GET', 'POST'))
@csrf_protect
@sensitive_variables()
def activate(request):
    _enabled()
    pending = mfa.get_pending_console_login(request)
    if pending is None:
        return redirect('console_login')
    if mfa.console_mfa_enrolled(pending.user):
        return redirect('console_mfa_challenge')
    template = 'control/mfa_activate.html'
    context = {'enrollment_pending': mfa.console_enrollment_pending(request, pending)}
    if request.method == 'GET':
        return render(request, template, context)
    limited = _check_limit(request, template, pending.user, **context)
    if limited is not None:
        return limited

    try:
        action = request.POST.get('action')
        if action == 'start' and not context['enrollment_pending']:
            form = ActivationForm(request.POST)
            if not form.is_valid():
                raise mfa.ConsoleMFAError(gettext('请填写有效的激活码。'))
            provisioning = mfa.begin_console_enrollment(request, pending, form.cleaned_data['activation_code'])
            return render(request, template, {'enrollment_pending': True, 'provisioning': provisioning})
        if action != 'confirm':
            raise mfa.ConsoleMFAError(gettext('请完成当前绑定步骤。'))
        form = VerificationForm(request.POST)
        if not form.is_valid():
            raise mfa.ConsoleMFAError(_DENIED)
        with transaction.atomic():
            codes = mfa.confirm_console_enrollment(request, pending, form.cleaned_data['code'])
            if not mfa.complete_pending_console_login(request, pending, method='activation'):
                raise mfa.ConsoleMFAError(gettext('绑定请求已失效，请重新登录。'))
    except mfa.ConsoleMFAError as error:
        return _failure(request, template, user=pending.user, status=401, error=error_message(error), **context)
    except (AuditPersistenceError, DatabaseError, OSError, RedisError):
        return _failure(request, template, user=pending.user, status=503, error=_FAILED, **context)
    return render(request, 'control/mfa_recovery_codes.html', {'recovery_codes': codes})


@sensitive_post_parameters()
@console_session
@require_http_methods(('GET', 'POST'))
@csrf_protect
@sensitive_variables()
def challenge(request):
    from .admin_passkeys import has_admin_passkey

    _enabled()
    pending = mfa.get_pending_console_login(request)
    if pending is None:
        return redirect('console_login')
    if not mfa.console_mfa_enrolled(pending.user):
        return redirect('console_mfa_activate')
    template = 'control/mfa_challenge.html'
    context = {'passkey_available': has_admin_passkey(pending.user)}
    if request.method == 'GET':
        return render(request, template, context)
    limited = _check_limit(request, template, pending.user, **context)
    if limited is not None:
        return limited
    form = VerificationForm(request.POST)
    if form.is_valid():
        try:
            with transaction.atomic():
                method = mfa.verify_console_factor(pending.user, form.cleaned_data['code'], expected_epoch=pending.epoch)
                if method and mfa.complete_pending_console_login(request, pending, method=method):
                    return redirect('console_home')
                raise mfa.ConsoleMFAError(_DENIED)
        except mfa.ConsoleMFAError:
            pass
        except (AuditPersistenceError, DatabaseError, OSError, RedisError):
            return _failure(request, template, user=pending.user, status=503, error=_FAILED, **context)
    return _failure(request, template, user=pending.user, status=401, error=_DENIED, **context)


@sensitive_post_parameters()
@console_access()
@require_http_methods(('GET', 'POST'))
@csrf_protect
@sensitive_variables()
def reauth(request):
    _enabled()
    template = 'control/mfa_reauth.html'
    if request.method == 'GET':
        return render(request, template)
    limited = _check_limit(request, template, request.user)
    if limited is not None:
        return limited
    form = VerificationForm(request.POST)
    try:
        with transaction.atomic():
            if form.is_valid() and mfa.reverify_console_session(request, form.cleaned_data['code']):
                return render(request, template, {'verified': True})
    except (AuditPersistenceError, DatabaseError):
        return _failure(request, template, user=request.user, status=503, error=_FAILED)
    return _failure(request, template, user=request.user, status=401, error=_DENIED)


@console_access(recent=True)
@require_http_methods(('GET', 'POST'))
@csrf_protect
@sensitive_variables()
def security(request):
    from .admin_passkeys import admin_passkeys_enabled

    _enabled()
    template = 'control/mfa_security.html'
    context = {'passkey_management_available': admin_passkeys_enabled()}
    if request.method == 'GET':
        return render(request, template, context)
    try:
        action = request.POST.get('action')
        if action == 'recovery_codes':
            codes = mfa.replace_console_recovery_codes(request)
            return render(request, 'control/mfa_recovery_codes.html', {'recovery_codes': codes})
        if action == 'revoke_sessions':
            mfa.revoke_console_sessions(request.user)
            request.session.flush()
            return redirect('console_login')
    except (mfa.ConsoleMFAError, AuditPersistenceError, DatabaseError):
        return render(request, template, {**context, 'error': _FAILED}, status=503)
    return render(request, template, {**context, 'error': gettext('请选择要执行的操作。')}, status=400)
