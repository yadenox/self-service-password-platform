"""Validate and describe the business settings managed in the system console."""

import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import KW_ONLY, dataclass, field as dataclass_field, fields
from hashlib import blake2s

from django.views.decorators.debug import sensitive_variables

from utils.config.branding import normalize_border_radius, normalize_support_email, normalize_support_phone
from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.provider_locale import field_messages
from utils.config.realms import use_realm
from utils.config.schema_catalog import (
    apply_field_schema, catalog_paths, field_from_schema, validate_field as _valid,
    validate_field_shape as _typed,
)
from utils.config.schema_manifest import module_metadata


_MISSING = object()
_COLOR = re.compile(r'#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?')
_ASSET = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)*')
_IMAGE_TYPES = ('.avif', '.gif', '.ico', '.jpeg', '.jpg', '.png', '.webp')


@dataclass(frozen=True)
class ManagedField:
    path: str
    label: str
    kind: str = 'text'
    group: str = '常规'
    _: KW_ONLY
    choices: tuple = ()
    help_text: str = ''
    default: object = None
    secret: bool = False
    min_value: int | None = None
    max_value: int | None = None
    max_length: int | None = None
    read_only: bool = False
    validator: object = None
    credential_targets: tuple[str, ...] = ()
    allow_default_target: bool = False
    required_on_target_change: bool = False
    preserve_whitespace: bool = False
    editor: str = ''
    module: str = ''
    category: str = ''
    deployment_editable: bool = False
    yaml_first: bool = False
    _data_schema: dict | None = dataclass_field(default=None, repr=False, compare=False)
    _ui_schema: dict | None = dataclass_field(default=None, repr=False, compare=False)


def _image_path(value):
    path = value.removeprefix('/static/')
    return not value or bool(_ASSET.fullmatch(path) and path.lower().endswith(_IMAGE_TYPES))


def _brand_fields(prefix='branding', group='站点与品牌'):
    callbacks = {
        'branding.support.email': lambda value: not value or bool(normalize_support_email(value)),
        'branding.support.phone': lambda value: not value or bool(normalize_support_phone(value)),
        'branding.logo': _image_path,
        'branding.favicon': _image_path,
        'branding.theme.primary_color': lambda value: not value or bool(_COLOR.fullmatch(value)),
        'branding.theme.background_color': lambda value: not value or bool(_COLOR.fullmatch(value)),
    }
    for path in catalog_paths('appearance'):
        if path.startswith('branding.'):
            yield field_from_schema(path, instance_path=prefix + path.removeprefix('branding'), group=group,
                                    validator=callbacks.get(path))


def _common_fields(baseline):
    from utils.config.login import login_fields

    for path in catalog_paths('appearance'):
        if path.startswith('app.'):
            validator = (lambda value: bool(value.strip())) if path == 'app.title' else None
            yield field_from_schema(path, validator=validator)
    yield from _brand_fields()
    yield from login_fields()
    if baseline.has_realms:
        for realm in baseline.realm_names():
            yield from _brand_fields(f'realms.{realm}.branding', f'目录域 {realm} · 品牌')

    for path in catalog_paths('password-policy'):
        validator = (lambda values: len(values) <= 200 and all(value.strip() for value in values)
                     ) if path == 'password_policy.forbidden_patterns' else None
        yield field_from_schema(path, validator=validator)

    rate = 'security.rate_limiting'
    legacy = isinstance(baseline.get(f'{rate}.default_max_attempts'), dict)
    for path in catalog_paths('session-rate-limiting'):
        if legacy and path == f'{rate}.default_max_attempts':
            yield from (field_from_schema(name) for name in catalog_paths('session-rate-limiting-legacy'))
        elif not (legacy and path == f'{rate}.default_window_seconds'):
            yield field_from_schema(path)

    for path in catalog_paths('approvals'):
        if path == 'approvals.realms':
            realms = baseline.realm_names()
            yield field_from_schema(path, choices=tuple((realm, baseline.realm_label(realm)) for realm in realms),
                                    default=realms, validator=bool)
        else:
            yield field_from_schema(path)


def _config_copy(value):
    if isinstance(value, ConfigManager):
        value = value.to_dict()
    if not isinstance(value, Mapping):
        raise ConfigurationError('managed.baseline', '缺少已解析的 YAML 基线')
    config = ConfigManager()
    config._config = deepcopy(dict(value))
    return config


def managed_fields(baseline):
    """Return the fields available for the directory realms in the YAML baseline."""
    from utils.config.extensions import managed_extension_fields
    from utils.config.managed_identity import identity_fields
    from utils.config.managed_notifications import notification_fields

    baseline = _config_copy(baseline)
    result = (*_common_fields(baseline), *identity_fields(baseline), *notification_fields(baseline),
              *managed_extension_fields(baseline, include_schema_sms=False))
    paths = set()
    for item in sorted(result, key=lambda field: field.path.count('.')):
        elements = item.path.split('.')
        if item.path in paths or any('.'.join(elements[:index]) in paths for index in range(1, len(elements))):
            raise ConfigurationError('managed.schema', '配置中心定义了重复或重叠字段')
        paths.add(item.path)
    return tuple(apply_field_schema(item) for item in result)


def deployment_fields(raw):
    from utils.config.extensions import managed_extension_fields

    baseline = _config_copy(raw)
    for item in (*_common_fields(baseline), *managed_extension_fields(baseline)):
        if item.deployment_editable and not item.secret:
            yield apply_field_schema(item)


def same_config_value(left, right):
    """Compare nested editor values without equating true, 1 and 1.0."""
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(same_config_value(value, right[key]) for key, value in left.items())
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(same_config_value(a, b) for a, b in zip(left, right))
    if isinstance(left, (int, float)) and type(left) is not type(right):
        return False
    return left == right


def normalize_editor_value(item, value):
    """Use the same text normalization for both configuration editors."""
    if item['secret']:
        return value
    kind = item['kind']
    preserve_whitespace = item.get('preserve_whitespace', False)
    if kind in ('text', 'textarea') and isinstance(value, str):
        if kind == 'textarea':
            value = value.replace('\r\n', '\n')
        return value if preserve_whitespace else value.strip()
    if kind in ('string_list', 'choices') and isinstance(value, list) and not preserve_whitespace:
        return [entry.strip() if isinstance(entry, str) else entry for entry in value]
    if item.get('editor') == 'recovery_policy' and value and isinstance(value, list):
        if all(isinstance(entry, str) for entry in value):
            return [value]
    return value


def _get(data, path):
    return ConfigManager._lookup(data, path.split('.'), _MISSING)


def extension_target_value(data, path, schema):
    """Resolve credential destinations using the declared whole-field default."""
    value = _get(data, path)
    if value is not _MISSING:
        return value
    parts = path.split('.')
    for end in range(len(parts), 0, -1):
        prefix = '.'.join(parts[:end])
        field = schema.get(prefix)
        if field is not None:
            if _get(data, prefix) is not _MISSING:
                return None
            return ConfigManager._lookup(field.default, parts[end:], None)
    return None


@sensitive_variables()
def _apply_value(data, path, value):
    keys = path.split('.')
    if keys[0] == 'realms':
        scoped = data['realms'][keys[1]]
        if keys[2] == 'recovery' and 'recovery' not in scoped:
            scoped['recovery'] = deepcopy(data.get('recovery', {}))
        if keys[2:4] == ['oauth', 'user_identifier_mapping']:
            oauth = scoped.setdefault('oauth', {})
            if isinstance(oauth, dict) and oauth.get('user_identifier_mapping') is None:
                oauth['user_identifier_mapping'] = deepcopy(data.get('oauth', {}).get('user_identifier_mapping', {}))
    container = data
    for key in keys[:-1]:
        container = container.setdefault(key, {})
        if not isinstance(container, dict):
            raise ConfigurationError(path, '上级配置项必须为映射')
    container[keys[-1]] = deepcopy(value)


@sensitive_variables()
def merge_overrides(baseline, overrides):
    """Apply a flat typed patch to a copy of the parsed baseline, without expanding variables."""
    config = _config_copy(baseline)
    by_path = {field.path: field for field in managed_fields(config) if not field.read_only}
    if not isinstance(overrides, Mapping) or any(path not in by_path for path in overrides):
        raise ConfigurationError('managed.overrides', '提交包含未开放编辑的配置项')

    for path, value in overrides.items():
        if not _valid(by_path[path], value):
            raise ConfigurationError(path, '填写符合类型和取值要求的配置值')

    # Apply global values first so a newly scoped section inherits this revision's values.
    for path in sorted(overrides, key=lambda path: path.startswith('realms.')):
        _apply_value(config._config, path, overrides[path])
    if any(path.startswith('ldap.scope.') or '.ldap.scope.' in path for path in overrides):
        from utils.config.ldap_scope import read_ldap_scope

        for realm in config.realm_names():
            with use_realm(realm, config=config):
                read_ldap_scope(config)
    return config


@sensitive_variables()
def validate_transport_transition(baseline, previous, candidate):
    # Keep existing credential fingerprints compatible with previously published revisions.
    def require_replacement(section, key, targets):
        path = section + key
        original = previous.get(path, baseline.get(path))
        if not original or candidate.get(path, baseline.get(path)) != original:
            return
        for target in targets:
            field = section + target
            if previous.get(field, baseline.get(field)) != candidate.get(field, baseline.get(field)):
                raise ConfigurationError(path, '更换连接目标或信任证书时须同时更新凭据。')

    require_replacement('notifications.email.', 'host_password', ('host', 'port', 'use_tls', 'use_ssl', 'host_user'))
    for realm in baseline.realm_names():
        prefix = f'realms.{realm}.' if baseline.has_realms else ''
        require_replacement(prefix + 'oauth_providers.oidc.', 'client_secret', ('ca_certs_file',))


@sensitive_variables()
def validate_overrides(baseline, overrides, environ, *, baseline_runtime=None):
    """Validate the merged configuration and build runtime settings without connecting to services."""
    from utils.config.django_runtime import build_runtime_settings
    from utils.config.directory_targets import validate_managed_directory_targets
    from utils.config.extensions import validate_extension_destination_changes
    from utils.config.managed_identity import validate_managed_providers
    from utils.config.managed_notifications import validate_managed_notifications
    from utils.config.managed_runtime import managed_runtime_changes

    config = merge_overrides(baseline, overrides)
    config.validate()
    baseline = _config_copy(baseline)
    validate_managed_directory_targets(baseline, config, overrides)
    validate_transport_transition(baseline, {}, overrides)
    validate_extension_destination_changes(baseline, config, overrides, managed_fields(baseline))
    validate_managed_providers(baseline, config, overrides.keys())
    validate_managed_notifications(config, overrides.keys())
    runtime = build_runtime_settings(config, environ)
    if overrides or baseline_runtime is not None:
        if baseline_runtime is None:
            baseline.validate()
            baseline_runtime = build_runtime_settings(baseline, environ)
        managed_runtime_changes(baseline_runtime, runtime)
    return config, runtime


def _effective_value(config, field):
    data = config.to_dict()
    value = _get(data, field.path)
    if field.path == 'branding.theme.border_radius' or field.path.endswith('.branding.theme.border_radius'):
        radius = normalize_border_radius(value)
        if radius is None and field.path.startswith('realms.'):
            radius = normalize_border_radius(_get(data, 'branding.theme.border_radius'))
        return radius if radius is not None else _MISSING
    if field.path == 'auth.providers':
        return config.enabled_providers()
    if field.path == 'auth.directory_login':
        return config.directory_login_enabled()
    if field.path.startswith('realms.'):
        _, realm, scoped = field.path.split('.', 2)
        if scoped.startswith(('recovery.', 'oauth.user_identifier_mapping.')) or scoped in ('providers', 'directory_login'):
            with use_realm(realm, config=config):
                if scoped == 'providers':
                    return config.enabled_providers()
                if scoped == 'directory_login':
                    return config.directory_login_enabled()
                return config.get(scoped, _MISSING)
        if (value is _MISSING or value == '') and scoped.startswith('branding.'):
            return _get(data, scoped)
    return value


def _public_value(field, value):
    if field.secret:
        return None
    if value is _MISSING:
        value = field.default
    if value is None:
        return None
    return deepcopy(value) if _valid(field, value) else None


def _module_metadata(field):
    parts = field.path.split('.')
    realm = parts[1] if parts[0] == 'realms' else None
    scoped = parts[2:] if realm is not None else parts
    entry = module_metadata(field.path) or {}
    topic = entry.get('topic', scoped[0])
    # Legacy settings routes and drafts continue to use the original IDs and categories.
    category = field.category or entry.get('legacyCategory', 'directory')
    default_realm = category == 'directory'
    if not field.category:
        default_realm = entry.get('defaultRealm', default_realm)
    if realm is None and default_realm:
        realm = 'default'
    module_id = f'{realm}.{topic}' if realm is not None else topic
    if field.module:
        topic = f'{topic}.{field.module}'
        # The subgroup boundary must be distinct from realm and section separators.
        module_id = f'{module_id}..{field.module}'
    if not re.fullmatch(r'[a-z0-9._-]{1,100}', module_id):
        module_id = f'module-{blake2s(module_id.encode(), digest_size=12).hexdigest()}'
    return {
        'module_id': module_id, 'module_label': field.group, 'category': category,
        'realm': realm, 'topic': topic,
        'module_category': entry.get('category', category),
        'module_label_key': entry.get('labelKey') if not field.module else None,
        'module_icon': entry.get('icon'), 'module_order': entry.get('order', 10000),
        **field_messages(field),
    }


@sensitive_variables()
def describe_managed_fields(baseline, overrides=None):
    """Return typed rows for the console. Credential values are always omitted."""
    overrides = {} if overrides is None else overrides
    schema = managed_fields(baseline)
    if not isinstance(overrides, Mapping):
        raise ConfigurationError('managed.overrides', '提交包含未开放编辑的配置项')
    secret_paths = {field.path for field in schema if field.secret and not field.read_only}
    display_overrides = {path: value for path, value in overrides.items() if path not in secret_paths}
    config = merge_overrides(baseline, display_overrides)
    raw = baseline.to_dict() if isinstance(baseline, ConfigManager) else baseline
    rows = []
    for field in schema:
        value = overrides[field.path] if field.path in secret_paths and field.path in overrides else _effective_value(config, field)
        row = {item.name: deepcopy(getattr(field, item.name)) for item in fields(ManagedField)
               if item.name not in ('default', 'validator', 'credential_targets', 'module', 'category',
                                    'allow_default_target', 'required_on_target_change', '_data_schema', '_ui_schema')}
        configured = value is not _MISSING and value is not None and value != ''
        if field.secret:
            configured = isinstance(value, str) and bool(value.strip())
        source = ('managed' if field.path in overrides else 'deployment' if _get(raw, field.path) is not _MISSING
                  else 'inherited' if value is not _MISSING else 'default' if field.default is not None else 'unset')
        public = _public_value(field, value)
        current = public
        if configured and not field.secret and public is None and field.kind == 'integer' and type(value) is int:
            current = value
        status = 'default' if source == 'default' and public is not None else 'unconfigured'
        if configured:
            status = 'invalid' if not field.secret and public is None else 'configured'
        row.update(
            default=_public_value(field, field.default), value=public,
            configured=configured, overridden=field.path in overrides,
            current_value=current, source=source, status=status,
            **_module_metadata(field),
        )
        rows.append(row)
    return rows


@sensitive_variables()
def preserve_directory_login(baseline, previous, proposed, changes, remove, fields_by_path):
    """Keep implicit password access stable when editing external providers."""
    touched = set(changes) | set(remove)
    prefixes = [path.removesuffix('providers') for path in touched
                if path == 'auth.providers' or re.fullmatch(r'realms\.[^.]+\.providers', path)]
    if not prefixes:
        return
    before = merge_overrides(baseline, previous)
    after = merge_overrides(baseline, proposed)
    for prefix in prefixes:
        path = prefix + 'directory_login'
        if path in touched:
            continue
        field = fields_by_path[path]
        original = _effective_value(before, field)
        if original != _effective_value(after, field):
            proposed[path] = original


@sensitive_variables()
def safe_diff(baseline, previous, proposed):
    """Describe changes to managed fields without exposing credential values."""
    previous = {} if previous is None else previous
    proposed = {} if proposed is None else proposed
    before = merge_overrides(baseline, previous)
    after = merge_overrides(baseline, proposed)
    result = []
    for field in managed_fields(baseline):
        path = field.path
        old_value = _effective_value(before, field)
        new_value = _effective_value(after, field)
        if (same_config_value(previous.get(path, _MISSING), proposed.get(path, _MISSING))
                and same_config_value(old_value, new_value)):
            continue
        if field.secret:
            old_value, new_value = (
                '已配置' if isinstance(value, str) and value.strip() else '未配置'
                for value in (old_value, new_value)
            )
        else:
            old_value = _public_value(field, old_value)
            new_value = _public_value(field, new_value)
        row = {'path': path, 'label': field.label, 'secret': field.secret,
               'before': old_value, 'after': new_value}
        if path == 'auth.directory_login' or re.fullmatch(r'realms\.[^.]+\.directory_login', path):
            if path not in proposed:
                row['source_note'] = '沿用部署配置'
            elif path not in previous and old_value == new_value:
                row['source_note'] = '保留当前开关，后续独立管理'
        if path in previous and path not in proposed and 'source_note' not in row:
            row['source_note'] = '撤销覆盖，恢复启动值或默认值'
        result.append(row)
    return result
