"""Localize configuration metadata without translating its deployed values."""

import re

from django.utils.translation import gettext

from utils.config import provider_locale
from utils.config.extensions import _providers
from utils.config.login import BUTTON_HELP, BUTTON_LABEL
from utils.config.schema_i18n import field_declaration, schema_field_text, schema_text
from utils.config.schema_manifest import plugin_owns_schema
from utils.plugins import Plugin


_ADAPTER_KINDS = {'oauth': 'authentication', 'sms': 'sms', 'office': 'notifications'}
_LOGIN_ORDER = re.compile(
    r'每行填写一个标识。未列出的方式按默认顺序排列。可选值为 ([a-z0-9_-]+(?:、[a-z0-9_-]+)*)。'
    r'本地管理员入口始终排在最后。'
)


def builtin_adapter(kind, provider):
    if kind == 'office':
        from apps.password_manager.office_notifications import office_message_adapters

        adapter = office_message_adapters().get(provider)
    else:
        adapter = _providers(kind).get(provider)
    if adapter is None:
        return False
    plugin = vars(adapter).get('__plugin__')
    return (isinstance(plugin, Plugin) and (plugin.kind, plugin.id) == (_ADAPTER_KINDS[kind], provider)
            and plugin_owns_schema(plugin))


def _unscoped_path(path):
    return path.split('.', 2)[-1] if path.startswith('realms.') else path


def builtin_field(path):
    path = _unscoped_path(path)
    parts = path.split('.')
    if parts[0] == 'extensions':
        return False
    if parts[0] == 'oauth_providers' and len(parts) >= 2:
        return builtin_adapter('oauth', parts[1])
    if parts[:2] == ['oauth', 'user_identifier_mapping'] and len(parts) >= 3:
        return builtin_adapter('oauth', parts[2])
    if parts[:2] == ['login', 'labels'] and len(parts) >= 3:
        return parts[2] == 'directory' or provider_locale.registered_login(parts[2]) is not None
    if parts[:2] == ['notifications', 'office'] and len(parts) >= 3 and parts[2] not in ('operations', 'expiry'):
        return builtin_adapter('office', parts[2])
    if parts[0] == 'sms' and len(parts) >= 2 and parts[1] not in ('enabled', 'provider', 'code', 'rate_limiting'):
        return builtin_adapter('sms', parts[1])
    return True


def _login_button_text(path, text, attribute, source):
    prefix = 'login.labels.'
    path = _unscoped_path(path)
    if not path.startswith(prefix):
        return None
    provider = path.removeprefix(prefix)
    login = provider_locale.registered_login(provider)
    if login is None or text != source.format(provider=login.label):
        return None
    label = _provider_choice('login.primary', 'login.primary', 'oauth', provider, login.label)
    template = schema_text('login', f'ui.login_button.{attribute}') or source
    return template.replace('{provider}', label)


def field_label(item):
    path, label = item['path'], item['label']
    if caption := _login_button_text(path, label, 'label', BUTTON_LABEL):
        return caption
    if not builtin_field(path) or (declaration := field_declaration(path)) is None:
        return provider_locale.field_label(item) or label
    if label == (source := declaration[2]['label']):
        return schema_field_text(path, 'label') or gettext(source)
    return label


def _contextual_help(module, path, text):
    if path == 'login.order' and (match := _LOGIN_ORDER.fullmatch(text)):
        template = schema_field_text(path, 'help') or gettext(
            '每行填写一个标识。未列出的方式按默认顺序排列。可选值为 %(choices)s。本地管理员入口始终排在最后。'
        ).replace('%(choices)s', '{choices}')
        separator = schema_text('common', 'ui.choice_separator') or gettext('、')
        return template.replace('{choices}', separator.join(match[1].split('、')))
    if path == 'ldap.host' and text == '仅填主机名或 IP。连接组合须符合下方白名单。':
        return schema_text(module, 'field.ldap.host.help.allowlist') or gettext(text)
    if path.startswith('ldap.scope.') and text == '保留部署时的范围限制。':
        return schema_text(module, f'field.{path}.help.restricted') or gettext(text)
    if path == 'auth.providers' and text == '先补齐平台配置和凭据，再启用入口。移除旧 auth.provider 配置后可选空列表。':
        return schema_text(module, 'field.auth.providers.help.legacy') or gettext(text)
    return None


def field_help(item):
    path, text = item['path'], item['help_text']
    if caption := _login_button_text(path, text, 'help', BUTTON_HELP):
        return caption
    if not builtin_field(path) or (declaration := field_declaration(path)) is None:
        return provider_locale.field_help(item) or text
    module, canonical, ui = declaration
    if contextual := _contextual_help(module, canonical, text):
        return contextual
    source = ui.get('help_text', '')
    if text == source:
        return schema_field_text(path, 'help') or (gettext(source) if source else '')
    return text


def _provider_choice(path, canonical, kind, key, label):
    if not builtin_adapter(kind, key):
        return provider_locale.adapter_label(kind, key, label) or label
    if kind == 'sms':
        source = _providers('sms')[key].config_extension.label
    else:
        from utils.oauth import OAuthFactory

        source = OAuthFactory.login_label(key, admin=canonical == 'auth.providers')
    if label == source:
        if canonical == 'login.primary':
            return schema_field_text(path, 'choice', option=key) or oauth_label(key, label)
        return (schema_field_text(path, 'choice', option=key)
                or provider_locale.adapter_label(kind, key, label) or gettext(source))
    return label


def field_choices(item):
    choices = item['choices']
    path = item['path']
    if path == 'approvals.realms':
        return choices
    if not builtin_field(path) or (declaration := field_declaration(path)) is None:
        if 'pluginLocale' not in item:
            return choices
        return tuple((key, provider_locale.field_choice(item, key) or label) for key, label in choices)
    _, canonical, ui = declaration
    if canonical == 'sms.provider':
        return tuple((key, _provider_choice(path, canonical, 'sms', key, label)) for key, label in choices)
    if canonical in ('auth.providers', 'login.primary'):
        fixed = {'auto': '自动选择', 'directory': '企业账号登录'} if canonical == 'login.primary' else {}
        return tuple(
            (key, (schema_field_text(path, 'choice', option=key) or gettext(fixed[key]))
             if key in fixed and fixed[key] == label else _provider_choice(path, canonical, 'oauth', key, label))
            for key, label in choices
        )
    declared = dict(ui.get('choices', ()))
    if canonical == 'ldap.type':
        declared = {'ad': 'ad', 'openldap': 'openldap'}
    return tuple(
        (key, (schema_field_text(path, 'choice', option=key) or gettext(declared[key]))
         if key in declared and declared[key] == label else label)
        for key, label in choices
    )


def _oauth_metadata_text(provider, suffix=''):
    key = f'provider.oauth.{provider}{suffix}'
    return schema_text(f'oauth_providers.{provider}', key) or schema_text('common', key)


def oauth_label(provider, label):
    if not label or not builtin_adapter('oauth', provider):
        return provider_locale.adapter_label('oauth', provider, label) or label
    from utils.oauth import OAuthFactory

    if label == OAuthFactory.login_label(provider, admin=True):
        return _oauth_metadata_text(provider) or provider_locale.adapter_label('oauth', provider, label) or gettext(label)
    if label == OAuthFactory.login_label(provider):
        translated = provider_locale.authentication_label(provider, label)
        return (schema_field_text('login.primary', 'choice', option=provider)
                or _oauth_metadata_text(provider, '.login')
                or (translated if translated != label else gettext(label)))
    login = OAuthFactory.login_for(provider)
    if label == login.mapping_label:
        return _oauth_metadata_text(provider, '.mapping') or gettext(login.mapping_label)
    for field in login.required:
        if label == field.label:
            return _oauth_metadata_text(provider, f'.credential.{field.name}') or gettext(field.label)
    return label
