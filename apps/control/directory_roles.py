"""Resolve console roles from explicitly authorized directory identities."""

import json
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils.crypto import salted_hmac

from apps.control.directory_role_models import DirectoryConsolePrincipal, DirectoryRoleGrant
from apps.control.permissions import WEB_REALM_ROLES
from utils.config.realms import realm_names
from utils.ldap.errors import LDAPException


DIRECTORY_ROLES = ('system', *WEB_REALM_ROLES)
DIRECTORY_USERNAME_PREFIX = 'sspp-directory-'


class DirectoryRoleError(ValueError):
    pass


def _text(value, limit):
    return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() and bool(value.strip())


def directory_roles_enabled():
    return bool(getattr(settings, 'CONTROL_ENABLED', False) and getattr(settings, 'CONSOLE_MFA_REQUIRED', True))


def is_directory_user(user):
    return getattr(user, 'directory_console_principal', None) is not None


def directory_stable_id(user, realm):
    principal = getattr(user, 'directory_console_principal', None)
    return principal.stable_id if principal is not None and principal.realm == realm else None


def grant_directory_role(realm, subject_type, identifier, role, *, expected_stable_id=None):
    from utils.ldap import directory_admin

    if realm not in realm_names() or role not in DIRECTORY_ROLES or subject_type not in ('user', 'group'):
        raise DirectoryRoleError('角色或目录域无效。')
    if not _text(identifier, 2048):
        raise DirectoryRoleError('请提供有效的目录用户或组。')

    if subject_type == 'user':
        resolved = directory_admin.resolve_user(realm, identifier)
        name, dn = resolved.get('username'), ''
    else:
        resolved = directory_admin.resolve_group(realm, identifier)
        name, dn = resolved.get('name'), resolved.get('dn')
    stable_id = resolved.get('stable_id')
    if not _text(stable_id, 255) or not _text(name, 255) or subject_type == 'group' and not _text(dn, 2048):
        raise DirectoryRoleError('无法确认目录用户或组的稳定身份。')
    if expected_stable_id is not None and stable_id != expected_stable_id:
        raise DirectoryRoleError('目录对象已变化，请重新查询后确认授权。')

    return DirectoryRoleGrant.objects.get_or_create(
        realm=realm, subject_type=subject_type, stable_id=stable_id, role=role,
        defaults={'name': name, 'dn': dn},
    )


def list_directory_roles(realm=None):
    items = DirectoryRoleGrant.objects.all()
    return (items if realm is None else items.filter(realm=realm)).order_by('realm', 'subject_type', 'name', 'role', 'pk')


def revoke_directory_role(realm, grant_id, *, expected_revision=None):
    items = DirectoryRoleGrant.objects.filter(realm=realm, pk=grant_id)
    if expected_revision is not None:
        items = items.filter(revision=expected_revision)
    deleted, _ = items.delete()
    return bool(deleted)


def _effective_grants(realm, username, stable_id):
    if (not directory_roles_enabled() or realm not in realm_names()
            or not _text(username, 255) or not _text(stable_id, 255)):
        return ()

    assignments = DirectoryRoleGrant.objects.filter(
        Q(subject_type='user', stable_id=stable_id) | Q(subject_type='group'), realm=realm, role__in=DIRECTORY_ROLES,
    )
    grants = list(assignments.order_by('pk'))
    if not grants:
        return ()

    from utils.ldap import directory_admin

    groups = {
        grant.stable_id: {'stable_id': grant.stable_id, 'name': grant.name, 'dn': grant.dn}
        for grant in grants if grant.subject_type == 'group'
    }
    try:
        memberships = directory_admin.check_membership(realm, username, stable_id, list(groups.values()))
    except (LDAPException, OSError, ValueError):
        return ()
    if not isinstance(memberships, (set, frozenset)):
        return ()

    active = [grant for grant in grants if grant.subject_type == 'user' or grant.stable_id in memberships]
    revisions = {grant.revision for grant in active}
    if revisions != set(assignments.filter(revision__in=revisions).values_list('revision', flat=True)):
        return ()
    return active


def has_access(realm, username, stable_id):
    """Check real directory access without creating any console principal."""
    return bool(_effective_grants(realm, username, stable_id))


def _is_usable_shadow(user):
    return user.is_active and not user.is_staff and not user.is_superuser and not user.has_usable_password()


def resolve_principal(realm, username, stable_id, *, create=False):
    """Return an isolated Django user only after checking live directory roles."""
    if not has_access(realm, username, stable_id):
        return None
    records = DirectoryConsolePrincipal.objects.select_related('user').filter(realm=realm, stable_id=stable_id)
    principal = records.first()
    if principal is None and create:
        try:
            with transaction.atomic():
                user = get_user_model()(username=f'{DIRECTORY_USERNAME_PREFIX}{uuid4().hex}')
                user.set_unusable_password()
                user.save()
                principal = DirectoryConsolePrincipal.objects.create(
                    user=user, realm=realm, stable_id=stable_id, username=username,
                )
        except IntegrityError:
            # A concurrent request may already have created this same stable principal.
            principal = records.first()
            if principal is None:
                raise
    if principal is None or not _is_usable_shadow(principal.user):
        return None
    if create and principal.username != username:
        principal.username = username
        principal.save(update_fields=('username',))
    return principal.user


def session_roles(user):
    """Return live roles and a token identifying the authorization behind the session."""
    principal = getattr(user, 'directory_console_principal', None)
    if principal is None or not _is_usable_shadow(user):
        return False, {}, None
    grants = _effective_grants(principal.realm, principal.username, principal.stable_id)
    if not grants:
        return False, {}, None
    roles = {grant.role for grant in grants}
    scoped = frozenset(roles - {'system'})
    evidence = json.dumps([principal.realm, principal.stable_id, sorted(str(grant.revision) for grant in grants)])
    token = salted_hmac('sspp.console.directory-roles', evidence, algorithm='sha256').hexdigest()
    return 'system' in roles, {principal.realm: scoped} if scoped else {}, token
