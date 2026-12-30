from uuid import uuid4

from django.conf import settings
from django.db import models


class DirectoryConsolePrincipal(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='directory_console_principal',
    )
    realm = models.CharField(max_length=63)
    stable_id = models.CharField(max_length=255)
    username = models.CharField(max_length=255)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('realm', 'stable_id'), name='control_directory_principal'),
        ]


class DirectoryRoleGrant(models.Model):
    realm = models.CharField(max_length=63)
    subject_type = models.CharField(max_length=5, choices=(('user', 'User'), ('group', 'Group')))
    stable_id = models.CharField(max_length=255)
    name = models.CharField(max_length=255)
    dn = models.CharField(max_length=2048, blank=True)
    role = models.CharField(max_length=10)
    revision = models.UUIDField(default=uuid4, editable=False, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('realm', 'subject_type', 'stable_id', 'role'), name='control_directory_role_grant',
            ),
        ]
