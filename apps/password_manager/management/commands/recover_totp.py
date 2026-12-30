from django.core.management.base import BaseCommand, CommandError

from apps.password_manager.factors import FactorError, issue_totp_recovery
from utils.config.realms import realm_names, use_realm


class Command(BaseCommand):
    help = '撤销指定目录身份的动态口令并签发一次性开通恢复码'

    def add_arguments(self, parser):
        parser.add_argument('--realm', required=True)
        parser.add_argument('--stable-id', required=True)
        parser.add_argument('--confirm', action='store_true')

    def handle(self, *args, **options):
        realm = options['realm']
        stable_id = options['stable_id']
        if realm not in realm_names() or not stable_id or len(stable_id) > 255 or not stable_id.isprintable():
            raise CommandError('请指定有效的目录域和目录对象稳定标识')
        if not options['confirm']:
            raise CommandError('核对员工身份后，请加 --confirm 确认撤销和签发')
        try:
            with use_realm(realm):
                token = issue_totp_recovery(realm, stable_id)
        except FactorError as error:
            raise CommandError(str(error)) from None
        except Exception:
            raise CommandError('恢复服务暂时不可用') from None
        self.stdout.write(token)
