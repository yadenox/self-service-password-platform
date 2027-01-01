# -*- coding: utf-8 -*-
from django.urls import include, path
from django.views.generic.base import RedirectView
from apps.password_manager.account import api_account_status
from apps.password_manager import portal, recovery
from apps.password_manager.teams_entry import teams_entry
from apps.password_manager.views import (
    reset_password,
    home,
    index,
    unlock_account,
    messages,
    auth,
    send_sms_code,
    verify_sms_code,
    healthz
)
from apps.password_manager.api import (
    api_change_password,
    api_reset_password,
    api_unlock_account,
    api_password_rules,
    api_auth_status
)
from utils.auth_routes import AUTH_ENTRY_ALIASES, AUTH_ENTRY_NAME, AUTH_ENTRY_PATH
from utils.i18n.views import set_language

handler400 = 'config.error_views.bad_request'
handler403 = 'config.error_views.permission_denied'
handler404 = 'config.error_views.page_not_found'
handler500 = 'config.error_views.server_error'

urlpatterns = [
    path("favicon.ico", RedirectView.as_view(url='static/img/favicon.ico')),
    path('i18n/set-language/', set_language, name='set_language'),
    # 健康检查接口（用于容器心跳检测）
    path('healthz', healthz, name='healthz'),
    path('', home, name='index'),
    path('changePassword', index, {'manual': True}, name='changePassword'),
    path('login', portal.login, name='login'),
    path('logout', portal.logout, name='logout'),
    path('security', portal.security, name='security'),
    path('history', portal.history, name='history'),
    path('help', portal.help_page, name='help_page'),
    path('forgotPassword', recovery.forgot_password, name='forgot_password'),
    path('recover', recovery.recover, name='recover'),
    path('verify', recovery.verify, name='verify'),
    path(AUTH_ENTRY_PATH, auth, name=AUTH_ENTRY_NAME),
    *(path(route, auth, {'route_provider': provider}, name=name) for provider, route, name in AUTH_ENTRY_ALIASES),
    path('integrations/teams/', teams_entry, name='teams_entry'),
    path('resetPassword', reset_password, name='resetPassword'),
    path('unlockAccount', unlock_account, name='unlockAccount'),
    path('messages', messages, name='messages'),
    # SMS API端点
    path('api/sms/send', send_sms_code, name='send_sms_code'),
    path('api/sms/verify', verify_sms_code, name='send_sms_verify'),
    # 密码管理 API 端点
    path('api/password/change', api_change_password, name='api_change_password'),
    path('api/password/reset', api_reset_password, name='api_reset_password'),
    path('api/account/unlock', api_unlock_account, name='api_unlock_account'),
    path('api/account/status', api_account_status, name='api_account_status'),
    path('api/config/password-rules', api_password_rules, name='api_password_rules'),
    # 认证状态检查 API 端点
    path('api/auth/status', api_auth_status, name='api_auth_status'),
    path('', include('apps.password_manager.factor_urls')),
    path('', include('apps.password_manager.passkey_urls')),
    path('', include('apps.password_manager.contact_urls')),
    path('', include('apps.password_manager.service_urls')),
    path('', include('apps.password_manager.metrics_urls')),
    path('', include('apps.password_manager.approval_urls')),
    path('sso/saml/', include('apps.password_manager.saml_urls')),
    path('console/', include('apps.control.urls')),
]
