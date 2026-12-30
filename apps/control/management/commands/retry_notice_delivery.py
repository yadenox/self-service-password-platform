from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.control.notice_delivery import Outcome, retry_delivery
from utils.config.realms import realm_names


class Command(BaseCommand):
    help = '重新核对目录身份和提醒条件，再补发一条明确未受理的到期提醒。'

    def add_arguments(self, parser):
        parser.add_argument('--realm', required=True, help='通知记录所在目录域。')
        parser.add_argument('--id', type=UUID, required=True, help='通知记录 UUID。')

    def handle(self, *args, **options):
        from apps.password_manager.expiry_reminders import prepare_expiry_retry

        if not getattr(settings, 'CONTROL_ENABLED', False):
            raise CommandError('管理控制台尚未启用。')
        realm = options['realm']
        if realm not in realm_names():
            raise CommandError('目录域无效。')

        try:
            outcome = retry_delivery(realm, options['id'], prepare=prepare_expiry_retry)
        except Exception:
            raise CommandError('无法核对或完成补发，请查看通知记录。') from None
        if outcome is None:
            raise CommandError('当前目录域中没有符合补发条件的记录。')
        if outcome in (Outcome.UNKNOWN, Outcome.FAILED):
            raise CommandError(Outcome(outcome).label + '。')
        self.stdout.write(Outcome(outcome).label + '。')
