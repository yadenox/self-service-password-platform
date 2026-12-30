from apps.control.audit_retention import RetentionCommand
from apps.control.webhook_models import WebhookDelivery


class Command(RetentionCommand):
    help = "按目录域预演或清理超出保留期的已结束 Webhook 投递记录。"
    record_label = "Webhook 投递记录"
    audit_operation = "webhook_purge"

    def expired_records(self, realm, cutoff):
        state = WebhookDelivery.State
        return WebhookDelivery.objects.filter(
            realm=realm,
            state__in=(state.DELIVERED, state.FAILED, state.DISCARDED),
            finished_at__lt=cutoff,
        )
