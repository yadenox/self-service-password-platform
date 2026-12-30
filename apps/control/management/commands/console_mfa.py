from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.views.decorators.debug import sensitive_variables

from apps.control.mfa import (
    ACTIVATION_MINUTES, ConsoleMFAError, console_mfa_required, issue_console_activation, revoke_console_sessions,
)
from utils.audit_logger import AuditPersistenceError


class Command(BaseCommand):
    help = '为控制台管理员签发激活码、重置验证方式或撤销所有会话。'

    def add_arguments(self, parser):
        actions = parser.add_mutually_exclusive_group(required=True)
        actions.add_argument('--activate', metavar='USERNAME')
        actions.add_argument('--reset', metavar='USERNAME')
        actions.add_argument('--revoke-sessions', metavar='USERNAME')

    @sensitive_variables()
    def handle(self, *args, **options):
        if not getattr(settings, 'CONTROL_ENABLED', False) or not console_mfa_required():
            raise CommandError('请先启用管理控制台及多因素验证。')
        username = options['activate'] or options['reset'] or options['revoke_sessions']
        user_model = get_user_model()
        try:
            user = user_model._default_manager.get_by_natural_key(username)
        except user_model.DoesNotExist:
            raise CommandError('找不到指定的控制台账号。') from None
        try:
            if options['revoke_sessions']:
                revoke_console_sessions(user)
                self.stdout.write('已撤销该账号的控制台会话。')
                return
            activation = issue_console_activation(user, reset=bool(options['reset']))
        except ConsoleMFAError as error:
            raise CommandError(str(error)) from None
        except (AuditPersistenceError, DatabaseError):
            raise CommandError('无法保存管理台验证状态，请检查数据库。') from None
        self.stderr.write(f'请通过可信渠道交付以下激活码。{ACTIVATION_MINUTES} 分钟内可用一次。')
        self.stdout.write(activation)
