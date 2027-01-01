"""Application-owned authorization policy for employee identity entry points."""

from pathlib import Path

from utils.config.realms import use_realm


_BUNDLED_AUTH = Path(__file__).resolve().parents[2] / 'plugins' / 'authentication'
_CONSOLE_OFFICE_PROVIDERS = frozenset({'wework', 'ding', 'feishu'})
_OIDC_PROVIDER = 'oidc'
_OIDC_APPLICATION_FIELDS = ('issuer', 'client_id', 'tenant_claim', 'tenant_value', 'backchannel_origin', 'ca_certs_file')
_TEAMS_PROVIDER = 'entra'


def is_bundled_authentication_provider(name):
    from utils.oauth import OAuthFactory
    from utils.plugins import Plugin

    adapter = OAuthFactory.provider_class(name)
    plugin = vars(adapter).get('__plugin__') if adapter is not None else None
    return (isinstance(plugin, Plugin) and plugin.id == name and plugin.kind == 'authentication'
            and plugin.path == _BUNDLED_AUTH / name)


def _enabled_bundled_provider(config, name):
    return name in config.enabled_providers() and is_bundled_authentication_provider(name)


def oidc_console_scope(config, provider=_OIDC_PROVIDER):
    """Bind the opt-in to the current realm's OIDC identity settings."""
    section = f'oauth_providers.{_OIDC_PROVIDER}'
    if (provider != _OIDC_PROVIDER or not _enabled_bundled_provider(config, _OIDC_PROVIDER)
            or config.get(f'{section}.console_login', False) is not True):
        return None
    application = {field: config.get(f'{section}.{field}') for field in _OIDC_APPLICATION_FIELDS}
    domains = config.get(f'{section}.allowed_email_domains')
    if (not all(isinstance(application[field], str) and application[field] for field in ('issuer', 'client_id'))
            or not isinstance(domains, list) or not domains
            or not all(isinstance(domain, str) and domain for domain in domains)):
        return None
    return {'realm': config.current_realm(), 'application': application, 'domains': domains}


def trusts_console_employee_grant(config, grant):
    realm, provider = grant['realm'], grant['provider']
    if realm not in config.realm_names():
        return False
    with use_realm(realm, config=config):
        if provider == 'directory':
            return config.directory_login_enabled() is True
        if provider == _OIDC_PROVIDER:
            current = oidc_console_scope(config)
            return current is not None and grant.get('oidc_console') == current
        return provider in _CONSOLE_OFFICE_PROVIDERS and _enabled_bundled_provider(config, provider)


def teams_launcher_provider(config):
    """Select the authentication adapter approved for the Microsoft Teams launcher."""
    return _TEAMS_PROVIDER if _enabled_bundled_provider(config, _TEAMS_PROVIDER) else None
