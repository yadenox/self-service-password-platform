from utils.config import get_config
from utils.ldap.errors import LDAPException
from utils.ldap.factory import LDAPFactory


def authorization_in_directory_scope(username, stable_id):
    """Recheck an existing authorization on the primary when scope is configured."""
    scope = get_config().get('ldap.scope', {})
    if not isinstance(scope, dict):
        return False
    if not any(scope.values()):
        return True

    try:
        with LDAPFactory.create_adapter() as adapter:
            identity = adapter.resolve_identity(username)
            return identity['stable_id'] == stable_id
    except LDAPException:
        return False
