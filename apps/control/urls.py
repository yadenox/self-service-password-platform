from django.urls import include, path

from . import account_diagnostics, config_views, deployment_yaml, directory_login, integrations, mfa_views, views
from .config_directory import check_directory
from .plugin_views import plugin_inventory


urlpatterns = [
    path('', views.home, name='console_home'),
    path('login/', views.login_view, name='console_login'),
    path('employee/', directory_login.console_employee, name='console_employee'),
    path('logout/', views.logout_view, name='console_logout'),
    path('mfa/activate/', mfa_views.activate, name='console_mfa_activate'),
    path('mfa/challenge/', mfa_views.challenge, name='console_mfa_challenge'),
    path('mfa/reauth/', mfa_views.reauth, name='console_mfa_reauth'),
    path('mfa/security/', mfa_views.security, name='console_mfa_security'),
    path('password/change/', views.change_console_password, name='console_password_change'),
    path('realm/', views.switch_realm, name='console_realm'),
    path('roles/', views.role_management, name='console_roles'),
    path('settings/', config_views.config_settings, name='console_settings'),
    path('settings/deployment-yaml/', deployment_yaml.deployment_yaml, name='console_deployment_yaml'),
    path('branding/', config_views.branding_settings, name='console_branding'),
    path('integrations/', integrations.app_integrations, name='console_integrations'),
    path('integrations/plugins/', plugin_inventory, name='console_plugins'),
    path('integrations/<str:provider>/check/', integrations.check_integration, name='console_integration_check'),
    path('config/directory-check/', check_directory, name='console_config_directory_check'),
    path('config/restart-status/', config_views.restart_status, name='console_restart_status'),
    path('approvals/', views.approvals, name='console_approvals'),
    path('approvals/<uuid:approval_id>/<str:decision>/', views.approval_decision, name='console_approval_decision'),
    path('diagnostics/', views.diagnostics, name='console_diagnostics'),
    path('account-diagnostics/', account_diagnostics.diagnose_account, name='console_account_diagnostics'),
    path('testing/', views.testing, name='console_testing'),
    path('testing/<str:message_id>/reveal/', views.reveal_mock_code, name='console_testing_reveal'),
    path('', include('apps.control.audit_urls')),
    path('', include('apps.control.admin_passkey_urls')),
    path('', include('apps.control.directory_admin_urls')),
    path('', include('apps.control.notice_urls')),
    path('', include('apps.control.lockout_urls')),
]
