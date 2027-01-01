"""Platform-owned employee sign-in routes and their historical aliases."""


AUTH_ENTRY_NAME = 'auth'
AUTH_ENTRY_PATH = 'auth'
AUTH_ENTRY_ALIASES = tuple(
    (provider, f'{AUTH_ENTRY_PATH}/{provider}', f'{AUTH_ENTRY_NAME}_{provider}')
    for provider in ('wework', 'ding', 'feishu', 'oidc')
)
_ALIAS_NAMES = {provider: name for provider, _, name in AUTH_ENTRY_ALIASES}
AUTH_ENTRY_NAMES = frozenset((AUTH_ENTRY_NAME, *_ALIAS_NAMES.values()))
AUTH_ENTRY_PATHS = frozenset((f'/{AUTH_ENTRY_PATH}', *(f'/{path}' for _, path, _ in AUTH_ENTRY_ALIASES)))
OAUTH_CALLBACK_PARAMS = frozenset(('code', 'state', 'error', 'error_description', 'entry', 'iss'))


def uses_legacy_auth_alias(provider):
    from utils.config.login_trust import is_bundled_authentication_provider

    return provider in _ALIAS_NAMES and is_bundled_authentication_provider(provider)


def auth_entry_route(provider):
    """Choose the published entry independently of a realm's current enablement."""
    if uses_legacy_auth_alias(provider):
        return _ALIAS_NAMES[provider], {}
    return AUTH_ENTRY_NAME, {'provider': provider}
