from django.urls import path

from apps.password_manager import factors
from apps.password_manager.personal_codes import personal_recovery_codes


urlpatterns = [
    path('api/factors/email/send', factors.email_send, name='factor_email_send'),
    path('api/factors/email/verify', factors.email_verify, name='factor_email_verify'),
    path('api/factors/radius/verify', factors.radius_verify, name='factor_radius_verify'),
    path('api/factors/totp/status', factors.totp_status, name='factor_totp_status'),
    path('api/factors/totp/start', factors.totp_start, name='factor_totp_start'),
    path('api/factors/totp/confirm', factors.totp_confirm, name='factor_totp_confirm'),
    path('api/factors/totp/verify', factors.totp_verify, name='factor_totp_verify'),
    path('api/factors/totp/revoke', factors.totp_revoke, name='factor_totp_revoke'),
    path('security/recovery-codes', personal_recovery_codes, name='personal_recovery_codes'),
]
