from django.db.models import Q

from apps.control.approval_models import ApprovalRequest
from apps.control.audit_retention import RetentionCommand


class Command(RetentionCommand):
    help = "按目录域预演或清理超出保留期的已过期审批记录。"
    record_label = "审批记录"
    audit_operation = "approval_purge"

    def expired_records(self, realm, cutoff):
        return ApprovalRequest.objects.filter(
            Q(decided_at__isnull=True) | Q(decided_at__lt=cutoff),
            Q(consumed_at__isnull=True) | Q(consumed_at__lt=cutoff),
            realm=realm,
            created_at__lt=cutoff,
            expires_at__lt=cutoff,
        )
