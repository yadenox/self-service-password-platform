import re
from urllib.parse import urlencode

from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET

from utils import plugins
from utils.config import get_config
from utils.config.managed import _MISSING, _module_metadata, managed_fields, same_config_value
from utils.config.managed_runtime import get_yaml_baseline
from utils.config.realms import use_realm
from utils.config.schema_i18n import schema_text
from utils.config.schema_manifest import _PLUGIN_SECTIONS, rejected_plugin_schemas, schema_manifest

from . import file_config, mfa, schema_editor
from .pagination import paginate, table_query
from .permissions import console_access
from .schema_fields import describe_schema_fields


_PLUGIN_ID = re.compile(r'[a-z][a-z0-9_-]{0,62}')
_KIND_LABELS = {
    'authentication': _('外部认证'),
    'sms': _('短信'),
    'locales': _('语言包'),
    'notifications': _('通知'),
    'directory': _('目录'),
    'mfa': _('二次验证'),
}
_STATUS_LABELS = {
    'loaded': _('已加载'),
    'discovered': _('已发现'),
    'unloaded': _('未加载'),
    'rejected': _('加载失败'),
    'missing': _('未安装'),
}
_USAGE_CODES = {True: 'selected', False: 'unselected', None: 'not-applicable'}
_USAGE_LABELS = {'selected': _('已选用'), 'unselected': _('未选用'), 'not-applicable': _('不适用')}
_TABLE_FILTERS = (
    ('kind', _('类型'), tuple(_KIND_LABELS.items())),
    ('status', _('状态'), tuple(_STATUS_LABELS.items())),
    ('usage', _('配置选用'), tuple(_USAGE_LABELS.items())),
)
_SPECIAL_SELECTORS = {'sms': {'mock'}, 'notifications': {'email', 'sms'}}
_METADATA_DIAGNOSES = {
    'outside_root': _('插件路径超出部署目录。'),
    'unreadable': _('无法读取插件文件。'),
    'missing_manifest': _('缺少 manifest.json。'),
    'invalid_manifest': _('manifest.json 格式无效。'),
    'unsupported_api_version': _('插件 API 版本不受支持。'),
    'invalid_id': _('清单中的插件标识无效。'),
    'kind_mismatch': _('插件类型与所在目录不符。'),
    'invalid_version': _('插件版本格式无效。'),
    'invalid_capabilities': _('清单中的能力声明无效。'),
    'invalid_label': _('清单中的显示名称无效。'),
    'duplicate_id': _('多个插件声明了同一个标识。'),
    'id_mismatch': _('清单中的插件标识与目录名称不符。'),
    'missing_provider': _('缺少 provider.py。'),
    'missing_schema': _('缺少 schema.json。'),
    'invalid_schema': _('schema.json 格式无效。'),
}
_RUNTIME_DIAGNOSES = {
    'provider-import': _('无法加载插件实现。请查看服务启动日志。'),
    'provider-interface': _('插件实现不符合接口约定。'),
    '请检查模块依赖，并确保只定义一个适配器': _('无法加载插件实现。请查看服务启动日志。'),
    '无法导入模块或未找到唯一的实现类': _('无法加载插件实现。请查看服务启动日志。'),
    '请检查目录适配器模块及依赖。': _('无法加载插件实现。请查看服务启动日志。'),
    '构造函数或消息发送方法不符合接口约定': _('插件实现不符合接口约定。'),
    '模块名称、能力或字段声明无效': _('插件标识、能力或配置字段声明无效。'),
    '凭据绑定范围或字段名称无效': _('插件的凭据绑定范围或字段名称无效。'),
    '目录适配器标识重复或声明无效。': _('插件标识重复或声明无效。'),
    '模块标识与系统配置项重名，请更换标识': _('插件标识与系统配置项重名。'),
}


def _runtime_status(kind, plugin_ids):
    """Return registered IDs and rejection records without constructing providers."""
    if kind == 'authentication':
        from utils.oauth.factory import OAuthFactory

        return OAuthFactory.get_registered_providers(), OAuthFactory.rejected
    if kind == 'sms':
        from utils.sms.factory import SMSFactory

        return {name for name in plugin_ids if SMSFactory.get_provider_info(name)['registered']}, SMSFactory.rejected
    if kind == 'directory':
        from utils.ldap.factory import LDAPFactory

        return LDAPFactory.get_supported_types(), LDAPFactory.rejected
    if kind == 'locales':
        from utils.i18n.locale_plugins import locale_plugins

        return {plugin.id for plugin in locale_plugins()}, {}
    if kind == 'notifications':
        from apps.password_manager.office_notifications import office_message_adapters, office_message_rejections

        if office_message_adapters.cache_info().currsize:
            return office_message_adapters(), office_message_rejections()
    if kind == 'mfa':
        from utils.mfa_otp import otp_provider_statuses

        if records := otp_provider_statuses(initialize=False):
            return ({record['id'] for record in records if record['status'] == 'available'},
                    {record['id']: record['reason'] for record in records if record['status'] == 'rejected'})
    return None, {}


def _configuration_references(config):
    """Read selectors from the running configuration without examining credentials."""
    references = {kind: {} for kind in plugins.KINDS if kind != 'locales'}
    explicit = {kind: set() for kind in references}

    def add(kind, name, realm=None, *, configured=True):
        if isinstance(name, str) and _PLUGIN_ID.fullmatch(name):
            references[kind].setdefault(name, realm)
            if configured:
                explicit[kind].add(name)

    for realm in config.realm_names():
        with use_realm(realm, config=config):
            directory_type = config.get('ldap.type')
            add('directory', 'ad' if directory_type is None else directory_type, realm,
                configured=directory_type is not None)
            for name in config.enabled_providers():
                add('authentication', name, realm)
        prefix = f'realms.{realm}.' if config.has_realms else ''
        approvals = config.get(f'{prefix}notifications.approvals.channels')
        if isinstance(approvals, list):
            for name in approvals:
                add('notifications', name, realm)
        for name, channel in config.get_dict(f'{prefix}notifications.office').items():
            if isinstance(channel, dict) and channel.get('recipient_attribute'):
                add('notifications', name, realm)
    priority = config.get('notifications.expiry.channel_priority')
    if isinstance(priority, list):
        for name in priority:
            add('notifications', name)
    add('sms', config.get('sms.provider'))
    otp = config.get('mfa.radius.provider')
    add('mfa', 'radius' if otp is None and config.get('mfa.radius.enabled') is True else otp,
        configured=otp is not None)
    return references, explicit


@sensitive_variables()
def _configuration_modules(request, config):
    """Index visible configuration fields by path without retaining their values."""
    if not request.console_managed_config:
        return {}
    try:
        if not request.console_file_config:
            return {field.path: (_module_metadata(field)['module_id'], field.choices)
                    for field in managed_fields(get_yaml_baseline()) if not field.read_only}
        if not request.console_mfa_required or not mfa.recent_console_mfa(request):
            return {}
        snapshot, _read_only = schema_editor._view_snapshot()
        document = describe_schema_fields(snapshot['text'], config)
    except (file_config.FileError, ValueError, TypeError, RecursionError):
        return {}
    ui, properties = document['uiSchema'], document['dataSchema']['properties']
    data, sources = document['data'], document['sources']
    fields = {}
    for group in ui['groups']:
        for path in group['fields']:
            field = ui['fields'][path]
            if properties[path].get('readOnly') or field.get('read_only'):
                continue
            condition = field.get('visibleWhen')
            if condition and condition['path'] in properties:
                discriminator = condition['path']
                source = sources.get(discriminator, {})
                value = data.get(discriminator, _MISSING)
                if source.get('source') == 'environment' or source.get('redacted'):
                    value = _MISSING
                if value is not _MISSING and not same_config_value(value, condition['equals']):
                    continue
            fields[path] = (group['id'], field.get('choices', ()))
    return fields


def _settings_links(request, config, fields, kind, plugin_id, realm, *, loaded, referenced, schema_rejected):
    prefix = ''
    if config.has_realms and kind in ('authentication', 'directory', 'notifications'):
        realm = realm or request.console_realm or config.realm_names()[0]
        prefix = f'realms.{realm}.'
    provider_prefixes = {
        'authentication': f'{prefix}oauth_providers.{plugin_id}.',
        'sms': f'sms.{plugin_id}.',
        'directory': f'{prefix}ldap.{plugin_id}.',
        'notifications': f'{prefix}notifications.office.{plugin_id}.',
    }
    selectors = {
        'authentication': (f'{prefix or "auth."}providers',),
        'sms': ('sms.provider',),
        'directory': (f'{prefix}ldap.type',),
        'notifications': (f'{prefix}notifications.approvals.channels', 'notifications.expiry.channel_priority'),
    }
    direct_group = None
    if loaded and not schema_rejected and (section := provider_prefixes.get(kind)):
        direct_group = next((group for path, (group, _) in fields.items() if path.startswith(section)), None)
    selector_group = None
    for selector in selectors.get(kind, ()):
        if selector not in fields:
            continue
        group, choices = fields[selector]
        configured = config.get(selector) if kind == 'notifications' else None
        removable = referenced and (kind != 'notifications'
                                     or isinstance(configured, list) and plugin_id in configured)
        if any(choice[0] == plugin_id for choice in choices) or removable:
            selector_group = group
            break

    def url(group):
        if group is None:
            return ''
        query = {'mode': 'form', 'group': group} if request.console_file_config else {'group': group}
        return reverse('console_settings') + '?' + urlencode(query)

    return url(direct_group), url(selector_group)


def _inventory(request, config):
    references, explicit = _configuration_references(config)
    fields = _configuration_modules(request, config)
    schema_failures = {kind: set() for kind in plugins.KINDS}
    for record in rejected_plugin_schemas():
        kind, plugin_id = record.split('/', 1)
        schema_failures[kind].add(plugin_id)
    for kind in plugins.KINDS:
        discovered = {plugin.id: plugin for plugin in plugins.discover(kind)}
        issues = plugins.issues(kind)
        kind_references = references.get(kind, {})
        registered, rejected = _runtime_status(kind, discovered.keys() | kind_references.keys())
        failed_schemas = schema_failures[kind]
        known = discovered.keys() | issues.keys() | rejected.keys() | failed_schemas
        missing = explicit.get(kind, set()) - known - set(registered or ()) - _SPECIAL_SELECTORS.get(kind, set())
        for plugin_id in sorted(known | missing):
            plugin = discovered.get(plugin_id)
            valid_id = _PLUGIN_ID.fullmatch(plugin_id)
            referenced = plugin_id in kind_references if kind in references else None
            usage = _USAGE_CODES[referenced]
            diagnosis = ''
            if plugin_id in issues:
                status = 'rejected'
                diagnosis = _METADATA_DIAGNOSES.get(
                    issues[plugin_id], _('插件文件检查未通过。请核对部署端的安装内容。'),
                )
            elif plugin_id in rejected:
                status = 'rejected'
                diagnosis = _RUNTIME_DIAGNOSES.get(
                    rejected[plugin_id], _('接口或注册检查未通过。请查看服务启动日志。'),
                )
            elif plugin_id in missing:
                status = 'missing'
                diagnosis = _('当前运行配置仍引用此插件。请在部署端恢复插件，或移除该引用。')
            elif registered is None:
                status = 'discovered'
            elif plugin_id in registered:
                status = 'loaded'
            else:
                status = 'unloaded'
                diagnosis = _('当前进程未加载此插件。请核对安装内容与启动日志。')
            schema_rejected = plugin_id in failed_schemas
            settings_link, selection_link = '', ''
            if valid_id and fields:
                settings_link, selection_link = _settings_links(
                    request, config, fields, kind, plugin_id, kind_references.get(plugin_id),
                    loaded=status == 'loaded', referenced=referenced, schema_rejected=schema_rejected,
                )
            yield {
                'id': plugin_id if valid_id else '',
                'module': f'{_PLUGIN_SECTIONS[kind]}.{plugin_id}' if valid_id and kind in _PLUGIN_SECTIONS else '',
                'label': plugin.manifest.get('label') if plugin else None,
                'version': plugin.manifest['version'] if plugin else '',
                'capabilities': plugin.manifest.get('capabilities', ()) if plugin else (),
                'kind_code': kind,
                'kind': _KIND_LABELS[kind],
                'state': status,
                'status': _STATUS_LABELS[status],
                'diagnoses': tuple(text for text in (
                    diagnosis,
                    _('配置结构未通过校验。请核对插件的 schema.json 及其模块声明。') if schema_rejected else '',
                ) if text),
                'referenced': referenced,
                'usage_code': usage,
                'usage': _USAGE_LABELS[usage],
                'schema_rejected': schema_rejected,
                'settings_url': settings_link,
                'selection_url': selection_link,
            }


def _filtered_inventory(request, query):
    kind, status, usage = (query.get(key) for key in ('kind', 'status', 'usage'))
    terms = query.get('q', '').casefold().split()
    label_keys = {module['id']: module['labelKey'] for module in schema_manifest()['modules']}
    for row in _inventory(request, get_config()):
        if ((kind and row['kind_code'] != kind) or (status and row['state'] != status)
                or (usage and row['usage_code'] != usage)):
            continue
        module = row.pop('module')
        label = row.pop('label')
        if key := label_keys.get(module):
            translated = schema_text(module, key)
            if translated and translated.isprintable() and len(translated) <= 80:
                label = translated
        row['name'] = label or row['id']
        if terms:
            fields = [row[key] for key in ('name', 'id', 'kind', 'version', 'status', 'usage')]
            fields.extend(row['capabilities'])
            fields.extend(row['diagnoses'])
            searchable = [str(value).casefold() for value in fields]
            if not all(any(term in value for value in searchable) for term in terms):
                continue
        yield row


@console_access('system')
@require_GET
def plugin_inventory(request):
    settings_url = reverse('console_settings') if request.console_managed_config else ''
    if settings_url and request.console_file_config:
        settings_url += '?mode=form'
    query = table_query(request, search_param='q', filters=_TABLE_FILTERS)
    page = paginate(
        request, list(_filtered_inventory(request, query)), query=query, search_param='q',
        search_placeholder=_('搜索插件名称、标识或版本'), filters=_TABLE_FILTERS,
    )
    return render(request, 'control/plugins.html', {
        'page': page,
        'filtered': bool(query),
        'settings_url': settings_url,
    })
