from django.core.management.base import BaseCommand, CommandError

from apps.password_manager.webhooks import deliver_webhooks
from utils.config.config_manager import ConfigurationError
from utils.config.realms import realm_names


class Command(BaseCommand):
    help = '投递一个目录域中已到发送时间的 Webhook 事件。'

    def add_arguments(self, parser):
        parser.add_argument('--realm', help='目录域名称。配置多个目录域时必填。')
        parser.add_argument('--limit', type=int, default=100, help='本次最多处理的条目数。')

    def handle(self, *args, **options):
        names = realm_names()
        realm = options['realm'] or (names[0] if len(names) == 1 else None)
        if realm not in names:
            raise CommandError('请用 --realm 指定有效的目录域。')
        if not 1 <= options['limit'] <= 1000:
            raise CommandError('--limit 必须介于 1 和 1000 之间。')
        try:
            counts = deliver_webhooks(realm, options['limit'])
        except ConfigurationError as error:
            raise CommandError(str(error)) from None
        except Exception:
            raise CommandError('无法处理 Webhook 出箱。') from None
        self.stdout.write(
            f'Webhook 处理完成。已发送 {counts["delivered"]}，待重试 {counts["retry"]}，'
            f'已停止 {counts["discarded"]}，失败 {counts["failed"]}。'
        )
        if counts['failed']:
            raise CommandError('部分 Webhook 已达到重试上限或被接收端拒绝。')
