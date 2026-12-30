from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from utils.audit_logger import get_audit_logger
from utils.config.realms import realm_names, use_realm
from utils.ldap import directory_admin

from . import directory_roles, mfa


class DirectoryAdminActionError(ValueError):
    pass


def _audit(action, realm, actor, *, object_id='', status='success', persist=False):
    get_audit_logger().log_admin_event(
        f'console_directory_{action}', status, realm=realm,
        username=actor.get_username() if actor is not None else '',
        object_id=str(object_id), require_persistence=persist,
    )


def lookup_subject(realm, kind, identifier):
    if realm not in realm_names():
        raise DirectoryAdminActionError('请选择有效的目录域。')
    if kind == 'user':
        entry = directory_admin.resolve_user(realm, identifier)
        name, dn = entry['username'], ''
    elif kind == 'group':
        entry = directory_admin.resolve_group(realm, identifier)
        name, dn = entry['name'], entry['dn']
    else:
        raise DirectoryAdminActionError('请选择目录用户或目录组。')
    return {'name': name, 'dn': dn, 'stable_id': entry['stable_id']}


def audit_lookup(realm, actor, subject):
    _audit('lookup', realm, actor, object_id=subject['stable_id'])


def _prevent_own_role_change(actor, realm, kind, stable_id):
    if actor is not None and kind == 'user' and stable_id and stable_id == directory_roles.directory_stable_id(actor, realm):
        raise DirectoryAdminActionError('请由其他系统管理员调整你的角色。')


@transaction.atomic
def grant_role(realm, kind, identifier, role, *, actor=None, expected_stable_id=None):
    _prevent_own_role_change(actor, realm, kind, expected_stable_id)
    grant, created = directory_roles.grant_directory_role(
        realm, kind, identifier, role, expected_stable_id=expected_stable_id,
    )
    if created:
        _audit('grant', realm, actor, object_id=grant.pk, persist=True)
    return grant, created


@transaction.atomic
def revoke_role(realm, grant_id, *, actor=None, expected_revision=None):
    grant = directory_roles.list_directory_roles(realm).filter(pk=grant_id).first()
    if grant is None or (expected_revision is not None and str(grant.revision) != expected_revision):
        raise DirectoryAdminActionError('此授权已变更，请重新核对列表。')
    _prevent_own_role_change(actor, realm, grant.subject_type, grant.stable_id)
    if not directory_roles.revoke_directory_role(realm, grant_id, expected_revision=grant.revision):
        raise DirectoryAdminActionError('此授权已撤回，请重新核对列表。')
    _audit('revoke', realm, actor, object_id=grant_id, persist=True)


@sensitive_variables()
def activate_user(realm, username, *, actor=None, expected_stable_id=None, reset=False):
    if not mfa.console_mfa_required():
        raise DirectoryAdminActionError('请先启用控制台多因素验证。')
    subject = lookup_subject(realm, 'user', username)
    if expected_stable_id is not None and expected_stable_id != subject['stable_id']:
        raise DirectoryAdminActionError('目录账号已变更，请重新核对。')
    with use_realm(realm), transaction.atomic():
        user = directory_roles.resolve_principal(realm, subject['name'], subject['stable_id'], create=not reset)
        if user is None:
            raise DirectoryAdminActionError('此目录账号没有可用的控制台授权。')
        if reset and not mfa.console_mfa_enrolled(user):
            raise DirectoryAdminActionError('此账号尚未绑定验证器，请签发首次登录激活码。')
        activation = mfa.issue_console_activation(user, reset=reset)
        _audit('reset' if reset else 'activation', realm, actor, object_id=subject['stable_id'], persist=True)
    return activation


def revoke_user_sessions(realm, username):
    subject = lookup_subject(realm, 'user', username)
    with use_realm(realm), transaction.atomic():
        user = directory_roles.resolve_principal(realm, subject['name'], subject['stable_id'])
        if user is None:
            raise DirectoryAdminActionError('找不到已登记且仍获授权的目录管理员。')
        mfa.revoke_console_sessions(user)
        _audit('revoke_sessions', realm, None, object_id=subject['stable_id'], persist=True)
