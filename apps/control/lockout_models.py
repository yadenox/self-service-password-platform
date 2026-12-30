from django.db import models


class LockoutEvent(models.Model):
    class Kind(models.TextChoices):
        AD = 'ad', 'Active Directory'
        OPENLDAP = 'openldap', 'OpenLDAP'

    realm = models.CharField(max_length=63)
    kind = models.CharField(max_length=8, choices=Kind.choices)
    occurred_at = models.DateTimeField()
    fingerprint = models.CharField(max_length=64)
    account_key = models.CharField(max_length=64)
    source_key = models.CharField(max_length=64, blank=True, default='')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('realm', 'fingerprint'), name='lockout_realm_fingerprint_uniq'),
        ]
        indexes = [
            models.Index(fields=('realm', 'occurred_at'), name='lockout_realm_time_idx'),
            models.Index(fields=('realm', 'account_key', 'occurred_at'), name='lockout_account_time_idx'),
        ]
