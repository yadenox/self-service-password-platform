from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from apps.control.directory_roles import is_directory_user
from apps.control.models import ControlIdentity
from utils.audit_logger import AuditPersistenceError, get_audit_logger
from utils.config.realms import realm_names, use_realm
from utils.ldap.errors import LDAPException
from utils.ldap.factory import LDAPFactory


class Command(BaseCommand):
    help = '核实审批员对应的员工目录账号，或移除已有绑定。'

    def add_arguments(self, parser):
        parser.add_argument('username', help='控制台账号。')
        parser.add_argument('realm', help='目录域名称。')
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument('--directory-user', help='在指定目录域中查找该员工的登录名。')
        action.add_argument('--remove', action='store_true', help='移除指定目录域内的账号绑定。')

    def handle(self, *args, **options):
        if not getattr(settings, 'CONTROL_ENABLED', False):
            raise CommandError('请先启用管理控制台。')
        realm = options['realm']
        if realm not in realm_names():
            raise CommandError('目录域无效。')
        user_model = get_user_model()
        try:
            user = user_model._default_manager.get_by_natural_key(options['username'])
        except user_model.DoesNotExist:
            raise CommandError('找不到指定的控制台账号。') from None
        if is_directory_user(user):
            raise CommandError('目录管理员的审批身份来自其目录账号。')

        if options['remove']:
            try:
                with transaction.atomic():
                    ControlIdentity.objects.filter(user=user, realm=realm).delete()
                    self._record('console_identity_remove', realm, user)
            except AuditPersistenceError:
                raise CommandError('无法保存审计记录，身份绑定未变更。') from None
        else:
            try:
                with use_realm(realm), LDAPFactory.create_adapter() as adapter:
                    stable_id = adapter.resolve_identity(options['directory_user'])['stable_id']
            except (LDAPException, KeyError):
                raise CommandError('无法在指定的目录域确认该员工身份。') from None
            if not isinstance(stable_id, str) or not 0 < len(stable_id) <= 255:
                raise CommandError('目录未返回可用的稳定标识。')
            try:
                with transaction.atomic():
                    binding, _ = ControlIdentity.objects.get_or_create(
                        user=user, realm=realm, defaults={'stable_id': stable_id},
                    )
                    if binding.stable_id != stable_id:
                        raise CommandError('这个控制台账号已有不同的员工绑定。请核对后单独移除旧绑定。')
                    self._record('console_identity_set', realm, user)
            except IntegrityError:
                raise CommandError('该员工已绑定到其他控制台账号。') from None
            except AuditPersistenceError:
                raise CommandError('无法保存审计记录，身份绑定未变更。') from None

        self.stdout.write('审批员身份绑定已更新。')

    @staticmethod
    def _record(operation, realm, user):
        get_audit_logger().log_admin_event(
            operation, 'success', realm=realm, object_id=str(user.pk), require_persistence=True,
        )
