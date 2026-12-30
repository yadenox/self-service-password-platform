import hashlib
import re

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables

from apps.control import directory_admin_actions as actions
from apps.control import directory_roles, mfa
from utils.audit_logger import AuditPersistenceError
from utils.config.realms import realm_names
from utils.ldap.errors import LDAPException


class Command(BaseCommand):
    help = '查看、授予或撤回目录用户和组的控制台角色，或为目录用户签发首次登录激活码。'

    def add_arguments(self, parser):
        subcommands = parser.add_subparsers(dest='action', required=True)
        grant = subcommands.add_parser('grant', help='为精确匹配的目录用户或组授予角色。')
        grant.add_argument('subject_type', choices=('user', 'group'))
        grant.add_argument('identifier', help='目录账号、组名或完整组 DN。')
        grant.add_argument('role', choices=directory_roles.DIRECTORY_ROLES)
        grant.add_argument('--expected-id-sha256', help='复核预先确认的目录稳定标识的 SHA-256 值。')

        listing = subcommands.add_parser('list', help='查看已配置的目录授权。')
        revoke = subcommands.add_parser('revoke', help='根据授权编号撤回角色。')
        revoke.add_argument('grant_id', type=int)
        activate = subcommands.add_parser('activate', help='向已获授权的目录用户签发首次登录激活码。')
        activate.add_argument('username')
        reset = subcommands.add_parser('reset', help='重置已获授权的目录管理员的多因素验证并签发激活码。')
        reset.add_argument('username')
        revoke_sessions = subcommands.add_parser('revoke-sessions', help='撤销目录管理员的控制台会话。')
        revoke_sessions.add_argument('username')
        for subcommand in (grant, listing, revoke, activate, reset, revoke_sessions):
            subcommand.add_argument('--realm', metavar='REALM')

    @sensitive_variables()
    def handle(self, *args, **options):
        if not getattr(settings, 'CONTROL_ENABLED', False):
            raise CommandError('请先启用管理控制台。')
        names = realm_names()
        selected = options['realm']
        if selected is not None and selected not in names:
            raise CommandError('请选择有效的目录域。')
        realm = selected or names[0]
        try:
            if options['action'] == 'list':
                self._list(selected)
            elif options['action'] == 'grant':
                self._grant(realm, options)
            elif options['action'] == 'revoke':
                if not 0 < options['grant_id'] <= 2**63 - 1:
                    raise CommandError('请输入有效的授权编号。')
                actions.revoke_role(realm, options['grant_id'])
                self.stdout.write('已撤回目录授权。')
            elif options['action'] == 'revoke-sessions':
                actions.revoke_user_sessions(realm, options['username'])
                self.stdout.write('已撤销该目录管理员的控制台会话。')
            else:
                activation_code = actions.activate_user(realm, options['username'], reset=options['action'] == 'reset')
                self.stderr.write(f'请通过可信渠道交付以下激活码。{mfa.ACTIVATION_MINUTES} 分钟内可用一次。')
                self.stdout.write(activation_code)
        except (actions.DirectoryAdminActionError, directory_roles.DirectoryRoleError, mfa.ConsoleMFAError) as error:
            raise CommandError(str(error)) from None
        except LDAPException:
            raise CommandError('无法在主目录确认该对象。请核对目录域和名称后重试。') from None
        except (AuditPersistenceError, DatabaseError):
            raise CommandError('无法保存目录授权或审计记录，请检查数据库。') from None

    def _grant(self, realm, options):
        kind, identifier = options['subject_type'], options['identifier']
        expected_hash = options['expected_id_sha256']
        stable_id = None
        if expected_hash is not None:
            if not re.fullmatch(r'[0-9a-fA-F]{64}', expected_hash):
                raise CommandError('请输入 64 位十六进制 SHA-256 值。')
            stable_id = actions.lookup_subject(realm, kind, identifier)['stable_id']
            computed = hashlib.sha256(stable_id.encode('utf-8')).hexdigest()
            if not constant_time_compare(expected_hash.lower(), computed):
                raise CommandError('目录对象与预先确认的稳定标识不符，授权未变更。')
        grant, created = actions.grant_role(realm, kind, identifier, options['role'], expected_stable_id=stable_id)
        message = '已授予目录角色' if created else '目录角色已存在'
        self.stdout.write(f'{message}，授权编号 {grant.pk}。')

    def _list(self, realm):
        self.stdout.write('ID\tREALM\tTYPE\tNAME\tROLE')
        for grant in directory_roles.list_directory_roles(realm):
            name = ''.join(char if char.isprintable() else ' ' for char in grant.name)
            self.stdout.write(f'{grant.pk}\t{grant.realm}\t{grant.subject_type}\t{name}\t{grant.role}')
