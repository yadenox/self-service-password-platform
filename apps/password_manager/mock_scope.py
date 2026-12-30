"""Check whether a live directory identity is within the isolated test scope."""

from contextlib import nullcontext

from utils.config import get_config
from utils.config.realms import current_realm
from utils.ldap.adapter import LDAPAdapter
from utils.ldap.factory import LDAPFactory


def _group_dn_key(dn):
    key = LDAPAdapter._dn_key(dn)
    if len(key) < 2:
        raise ValueError('Expected a complete group DN')
    return key


def mock_identity_allowed(identity, *, adapter=None):
    """Recheck the target account and group membership on the primary directory."""
    try:
        from utils.config.mock import mock_enabled

        if not mock_enabled() or not isinstance(identity, dict):
            return False
        realm = current_realm()
        config = get_config()
        allowed_realms = config.get('mock.scope.allowed_realms', [])
        group_dns = config.get('mock.scope.allowed_groups', [])
        if (
            identity.get('realm') != realm or not isinstance(allowed_realms, list) or realm not in allowed_realms
            or not isinstance(group_dns, list) or not group_dns
            or not all(isinstance(identity.get(key), str) and identity[key] for key in ('username', 'dn', 'stable_id'))
        ):
            return False

        allowed_groups = {_group_dn_key(dn) for dn in group_dns}
        directory_context = LDAPFactory.create_adapter() if adapter is None else nullcontext(adapter)
        with directory_context as directory:
            directory._require_primary()
            resolved = directory.resolve_identity(identity['username'])
            if (
                resolved['username'].casefold() != identity['username'].casefold()
                or resolved['stable_id'] != identity['stable_id']
                or LDAPAdapter._dn_key(resolved['dn']) != LDAPAdapter._dn_key(identity['dn'])
            ):
                return False
            found, groups = directory.get_user_groups(resolved['username'])
            if found is not True or not isinstance(groups, (list, tuple)):
                return False
            actual_groups = {_group_dn_key(group) for group in groups}
            return bool(allowed_groups.intersection(actual_groups))
    except Exception:
        return False
