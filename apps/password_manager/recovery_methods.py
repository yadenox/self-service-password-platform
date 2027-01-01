from django.utils.translation import gettext_lazy

from utils.config.recovery import recovery_policy as recovery_groups


METHOD_LABELS = {
    'email': gettext_lazy('邮箱验证码'),
    'sms': gettext_lazy('短信验证码'),
    'totp': gettext_lazy('验证器动态码'),
    'recovery_code': gettext_lazy('备用恢复码'),
    'passkey': gettext_lazy('通行密钥'),
}


def begin_method(request, *, method, identity, challenge_id, operation, expires_at):
    if method in ('email', 'sms'):
        from .recovery_otp import begin_recovery_otp

        begin_recovery_otp(
            request, method=method, identity=identity, challenge_id=challenge_id,
            operation=operation, expires_at=expires_at,
        )
    elif method == 'passkey':
        from .passkeys import begin_recovery_passkey

        return begin_recovery_passkey(
            request, identity=identity, challenge_id=challenge_id,
            operation=operation, expires_at=expires_at,
        )
    return None


def verify_method(request, *, method, identity, challenge_id, operation, expires_at, response):
    if method == 'passkey':
        from .passkeys import verify_recovery_passkey

        return verify_recovery_passkey(
            request, identity=identity, challenge_id=challenge_id,
            operation=operation, expires_at=expires_at, response=response,
        )
    if identity is None:
        return False
    if method in ('email', 'sms'):
        from .recovery_otp import verify_recovery_otp

        return verify_recovery_otp(
            request, method=method, identity=identity, challenge_id=challenge_id,
            operation=operation, expires_at=expires_at, response=response,
        )
    if method == 'totp':
        from .factors import verify_recovery_totp

        return verify_recovery_totp(identity['realm'], identity['stable_id'], response)
    if method == 'recovery_code':
        from .personal_codes import verify_personal_code

        return verify_personal_code(identity['realm'], identity['stable_id'], response)
    return False
