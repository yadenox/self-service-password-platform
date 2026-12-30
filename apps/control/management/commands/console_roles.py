from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.control.directory_roles import is_directory_user
from apps.control.permissions import (
    ROLE_PERMISSIONS, bootstrap_roles, grant_role, mock_console_enabled, revoke_role, role_group_name,
)
from utils.audit_logger import AuditPersistenceError, get_audit_logger


class Command(BaseCommand):
    help = '初始化控制台角色，或为已有账号分配及撤回角色。'

    def add_arguments(self, parser):
        actions = parser.add_mutually_exclusive_group()
        actions.add_argument('--grant', metavar='USERNAME')
        actions.add_argument('--revoke', metavar='USERNAME')
        parser.add_argument('--role', choices=ROLE_PERMISSIONS)
        parser.add_argument('--realm')

    @transaction.atomic
    def handle(self, *args, **options):
        if not getattr(settings, 'CONTROL_ENABLED', False):
            raise CommandError('请先启用管理控制台。')
        username = options['grant'] or options['revoke']
        role, realm = options['role'], options['realm']
        if bool(username) != bool(role) or (realm and not role):
            raise CommandError('分配或撤回角色时请提供账号和角色。目录域角色还需指定 --realm。')
        if role:
            try:
                role_group_name(role, realm)
            except ValueError as error:
                raise CommandError(str(error)) from None
            if role == 'tester' and options['grant'] and not mock_console_enabled(realm):
                raise CommandError('此目录域未启用 Mock 测试收件箱。')
        try:
            bootstrap_roles()
        except RuntimeError as error:
            raise CommandError(str(error)) from None
        if not username:
            self.stdout.write('控制台角色已初始化。')
            return

        user_model = get_user_model()
        try:
            user = user_model._default_manager.get_by_natural_key(username)
        except user_model.DoesNotExist:
            raise CommandError('找不到指定的控制台账号。') from None
        if is_directory_user(user):
            raise CommandError('请使用 console_directory 管理目录管理员的授权。')

        if options['grant']:
            grant_role(user, role, realm)
            operation = 'console_role_grant'
        else:
            revoke_role(user, role, realm)
            operation = 'console_role_revoke'
        try:
            get_audit_logger().log_admin_event(
                operation, 'success', realm=realm or '', object_id=str(user.pk), require_persistence=True,
            )
        except AuditPersistenceError:
            raise CommandError('无法保存审计记录，角色未变更。') from None
        self.stdout.write('控制台角色已更新。')
