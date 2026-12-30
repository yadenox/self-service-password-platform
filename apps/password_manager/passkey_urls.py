from django.urls import path

from apps.password_manager import passkeys


urlpatterns = [
    path('security/passkeys/', passkeys.manage, name='passkeys'),
    path('api/passkeys/register/begin', passkeys.registration_begin, name='passkey_register_begin'),
    path('api/passkeys/register/finish', passkeys.registration_finish, name='passkey_register_finish'),
    path('api/passkeys/remove', passkeys.remove, name='passkey_remove'),
]
