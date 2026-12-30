from django.conf import settings
from django.db import models

from .approval_models import *
from .audit_models import *
from .config_models import BootstrapState, ManagedConfigDraft, ManagedConfigLock, ManagedConfigVersion
from .contact_models import PersonalRecoveryContact
from .factor_models import *
from .lockout_models import *
from .mfa_models import ConsoleMFA
from .passkey_models import PasskeyChallenge, PasskeyCredential
from .webhook_models import WebhookDelivery


class ControlIdentity(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="control_identities",
    )
    realm = models.CharField(max_length=64)
    stable_id = models.CharField(max_length=255)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("user", "realm"), name="control_user_realm_uniq"),
            models.UniqueConstraint(fields=("realm", "stable_id"), name="control_realm_stable_id_uniq"),
        ]
        permissions = [
            ("manage_console_users", "Can manage console users"),
            ("review_approval", "Can review approval requests"),
            ("view_audit", "Can view control audit events"),
            ("analyze_lockouts", "Can analyze directory lockouts"),
            ("view_diagnostics", "Can view control diagnostics"),
        ]


class PersonalRecoveryCodeSet(models.Model):
    realm = models.CharField(max_length=63)
    stable_id = models.CharField(max_length=255)
    code_digests = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("realm", "stable_id"), name="control_personal_codes_uniq"),
        ]


from .office_link_models import OfficeIdentityLink


from .admin_passkey_models import AdminPasskeyChallenge, AdminPasskeyCredential
from .notice_delivery_models import NoticeDelivery, NoticeRun
from .directory_role_models import DirectoryConsolePrincipal, DirectoryRoleGrant
