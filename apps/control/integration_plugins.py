"""Optional console declarations shipped with authentication plugins."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.utils.functional import Promise


Text = str | Promise
OFFICE_MEMBER_ID = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.@-]{0,127}')


def _https_url(value):
    if not isinstance(value, str) or re.search(r'[\s\\\x00-\x1f\x7f]', value):
        return False
    try:
        url = urlsplit(value)
        return (url.scheme == 'https' and bool(url.hostname) and url.username is None
                and url.password is None and url.port != 0 and not url.fragment)
    except ValueError:
        return False


@dataclass(frozen=True)
class Permission:
    key: str
    label: Text
    # None displays a declared authorization scope instead of a static permission identifier.
    value: str | None
    mappings: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ProbeDiagnostic:
    code: int
    message: Text


@dataclass(frozen=True, kw_only=True)
class TokenProbe:
    method: str
    endpoint: str
    # Each pair is a request parameter and a key in the plugin's OAuth settings.
    fields: tuple[tuple[str, str], ...]
    code_field: str
    token_field: str
    diagnostics: tuple[ProbeDiagnostic, ...] = ()

    def __post_init__(self):
        if (self.method not in ('GET', 'POST') or not _https_url(self.endpoint)
                or '?' in self.endpoint or '#' in self.endpoint):
            raise ValueError('The token probe requires a fixed HTTPS endpoint.')
        if (not isinstance(self.fields, tuple) or not self.fields
                or any(not isinstance(pair, tuple) or len(pair) != 2 for pair in self.fields)):
            raise ValueError('Token probe credentials require a parameter and a configuration field.')
        keys = (self.code_field, self.token_field, *(value for pair in self.fields for value in pair))
        if any(not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_]+', key) for key in keys):
            raise ValueError('The token probe requires named credential and response fields.')
        if any(type(item.code) is not int or item.code == 0 for item in self.diagnostics):
            raise ValueError('Token probe diagnostics must use nonzero integer codes.')


@dataclass(frozen=True, kw_only=True)
class OfficeLink:
    # Order is part of the persisted scope digest.
    scope_fields: tuple[str, ...]
    client_scope_fields: tuple[str, ...]
    member_field: str
    secondary_id_field: str
    member_pattern: re.Pattern[str] = OFFICE_MEMBER_ID
    numeric_scope_fields: frozenset[str] = frozenset()
    authorization_profile: str = ''
    authorization_scope_fields: tuple[str, ...] = ()
    alternate_identifiers: tuple[str, ...] = ()
    live_member_aliases: tuple[str, ...] = ()
    external_account_field: str = ''

    def __post_init__(self):
        fields = set(self.scope_fields)
        if (not fields or len(fields) != len(self.scope_fields) or not self.client_scope_fields
                or not set(self.client_scope_fields).issubset(fields)
                or not self.numeric_scope_fields.issubset(fields)
                or not set(self.authorization_scope_fields).issubset(fields)
                or bool(self.authorization_profile) != bool(self.authorization_scope_fields)):
            raise ValueError('The office link requires a scope that can be verified against the app and recipient.')
        names = (*self.scope_fields, self.member_field, self.secondary_id_field, *self.alternate_identifiers,
                 *self.live_member_aliases, *(name for name in (self.authorization_profile, self.external_account_field) if name))
        if (any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_]+', name) for name in names)
                or not isinstance(self.member_pattern, re.Pattern) or not isinstance(self.member_pattern.pattern, str)):
            raise ValueError('Office link profile and scope fields must be named explicitly.')


@dataclass(frozen=True, kw_only=True)
class ConsoleIntegration:
    show_credentials: bool = False
    validation_labels: tuple[tuple[str, Text], ...] = ()
    setup_groups: tuple[tuple[Text, tuple[tuple[str, Text], ...], Text], ...] = ()
    permissions: tuple[Permission, ...] = ()
    instructions: tuple[Text, ...] = ()
    admin_links: tuple[tuple[Text, str], ...] = ()
    scope_reader: Callable | None = None
    # The keys also allowlist the scope names that can be shown in the browser.
    scope_instructions: tuple[tuple[str, tuple[Text, ...]], ...] = ()
    token_probe: TokenProbe | None = None
    office_link: OfficeLink | None = None

    def __post_init__(self):
        valid_sources = {'origin', 'domain', 'home', 'callback'}
        if any(key not in valid_sources for _, fields, _ in self.setup_groups for key, _ in fields):
            raise ValueError('Setup links must use public site and callback values.')
        if any(not _https_url(url) for _, url in self.admin_links):
            raise ValueError('Administration links must use HTTPS.')
        if (not all(isinstance(item, Permission) for item in self.permissions)
                or self.scope_reader is not None and not callable(self.scope_reader)
                or self.token_probe is not None and not isinstance(self.token_probe, TokenProbe)
                or self.office_link is not None and not isinstance(self.office_link, OfficeLink)):
            raise ValueError('Invalid console integration declaration.')


_DEFAULT = ConsoleIntegration()


def console_integration(provider):
    from utils.oauth import OAuthFactory
    from utils.plugins import load_module

    adapter = OAuthFactory.provider_class(provider) if isinstance(provider, str) else None
    plugin = vars(adapter).get('__plugin__') if adapter is not None else None
    if plugin is None or plugin.kind != 'authentication':
        return _DEFAULT
    module = load_module(plugin, 'console')
    declaration = vars(module).get('integration') if module is not None else None
    return declaration if isinstance(declaration, ConsoleIntegration) else _DEFAULT
