from django.urls import path

from . import admin_passkeys


urlpatterns = [
    path('security/passkeys/', admin_passkeys.manage, name='console_admin_passkeys'),
    path('security/passkeys/register/begin/', admin_passkeys.registration_begin, name='console_admin_passkey_register_begin'),
    path('security/passkeys/register/finish/', admin_passkeys.registration_finish, name='console_admin_passkey_register_finish'),
    path('security/passkeys/<uuid:credential_id>/remove/', admin_passkeys.remove, name='console_admin_passkey_remove'),
    path('login/passkey/begin/', admin_passkeys.login_begin, name='console_admin_passkey_login_begin'),
    path('login/passkey/finish/', admin_passkeys.login_finish, name='console_admin_passkey_login_finish'),
]
