"""Export and apply protected edits to the deployment YAML on disk."""

import hashlib
import hmac
import json
import os
import re
import stat
import tempfile
from copy import deepcopy
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.views.decorators.debug import sensitive_variables
from ldap3.core.exceptions import LDAPInvalidDnError
from ldap3.utils.dn import parse_dn

from apps.control.config_yaml import ConfigYamlError, load_yaml_mapping
from utils.config.config_manager import ConfigManager, ConfigurationError, _replace_env_vars
from utils.config.django_runtime import build_runtime_settings, config_path
from utils.config.extensions import _providers, managed_extension_fields, validate_extension_destination_changes
from utils.config.login import validate_login_transition
from utils.config.managed import _valid, deployment_fields
from utils.ldap.factory import LDAPFactory
from utils.oauth import OAuthFactory
from utils.plugins import Plugin


MAX_PATCH_BYTES = 512 * 1024
_LEGACY_KIND = 'sspp-deployment-changes-v1'
_KIND = 'sspp-deployment-changes-v2'
DEPLOYMENT_CHANGE_KINDS = (_LEGACY_KIND, _KIND)
_PRESERVED = '__sspp_preserved__'
_MARKER = 'sspp:preserve:'
_FINGERPRINT = re.compile(r'[0-9a-f]{64}')
_KEEP = object()
_REALMS = object()
_TARGETS = object()
_OPTIONS = {'max_bytes': MAX_PATCH_BYTES, 'max_depth': 24, 'max_nodes': 19000}


class DeploymentChangeError(ValueError):
    """A deployment-change error with a fixed message safe for disclosure."""


def _choices(*allowed):
    return lambda value: type(value) is str and value in allowed


def _integer(maximum):
    return lambda value: type(value) is int and 0 < value <= maximum


def _boolean(value):
    return type(value) is bool


def _list(item):
    return lambda value: isinstance(value, list) and len(value) <= 100 and all(item(entry) for entry in value)


def _printable(value, maximum):
    return (isinstance(value, str) and len(value) <= maximum
            and all(character.isprintable() for character in value) and '${' not in value
            and not value.startswith(_MARKER))


def _display_name(value):
    return _printable(value, 120) and not any(character in value for character in ('://', '@', '?', '#'))


def _host(value):
    if not _printable(value, 253) or '%' in value:
        return False
    try:
        ip_address(value)
    except ValueError:
        return bool(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?', value))
    return True


def _allowed_host(value):
    if isinstance(value, str) and value.startswith('[') and value.endswith(']'):
        return ':' in value and _host(value[1:-1])
    return _host(value)


def _ldap_host(value):
    if _host(value):
        return True
    if (not _printable(value, 300) or not value.lower().startswith('ldaps://')
            or any(character.isspace() or character in '\\?#' for character in value)
            or value.endswith(':')):
        return False
    try:
        endpoint = urlsplit(value)
        return (_host(endpoint.hostname) and not endpoint.path
                and endpoint.username is None and endpoint.password is None and endpoint.port != 0)
    except ValueError:
        return False


def _dn(value):
    if not _printable(value, 1024):
        return False
    if not value:
        return True
    try:
        return bool(parse_dn(value, strip=True))
    except (LDAPInvalidDnError, ValueError):
        return False


def _origin(value):
    if not _printable(value, 300) or '\\' in value or any(char.isspace() for char in value):
        return False
    try:
        origin = urlsplit(value)
        return (origin.scheme in ('http', 'https') and _host(origin.hostname)
                and origin.username is None and origin.password is None
                and origin.port != 0 and origin.path in ('', '/') and '?' not in value and '#' not in value)
    except ValueError:
        return False


def _identifier(value):
    return ((type(value) is int and 0 < value < 2**63)
            or (isinstance(value, str) and bool(re.fullmatch(r'[A-Za-z0-9_-]{0,128}', value))))


_TLS = {
    'validate': _choices('required', 'optional', 'none'), 'validate_hostname': _boolean,
    'version': _choices('', 'TLSv1.2', 'TLSv1.3'), 'ciphers': _KEEP,
    'ca_certs_file': _KEEP, 'ca_certs_path': _KEEP, 'local_certificate_file': _KEEP,
    'local_private_key_file': _KEEP, 'local_private_key_password': _KEEP,
}
_LDAP = {
    'type': lambda value: LDAPFactory.adapter_type(value) is not None,
    'host': _ldap_host, 'domain': _host, 'port': _integer(65535),
    'base_dn': _dn, 'groups_base_dn': _dn, 'login_user': _KEEP, 'login_password': _KEEP,
    'use_ssl': _boolean, 'read_hosts': _list(_host), 'connection_timeout': _integer(3600),
    'response_timeout': _integer(3600), 'search_filter': _KEEP, 'user_dn_template': _KEEP,
    'managed_targets': _TARGETS,
    'scope': {key: _list(_dn) for key in ('allowed_ous', 'excluded_ous', 'allowed_groups')},
    'ad': {'authentication': _choices('ntlm', 'simple'), 'tls': _TLS,
           'channel_binding': _choices('auto', 'required', 'disabled')},
    'openldap': {'authentication': _choices('simple'), 'tls': _TLS, 'memberof_overlay': _boolean},
}
def _auth_provider(value):
    return isinstance(value, str) and (value == '' or OAuthFactory.login_for(value) is not None)


_AUTH = {
    'provider': _auth_provider, 'providers': _list(_auth_provider), 'directory_login': _boolean,
    'session_timeout': _integer(86400), 'session_expire_at_browser_close': _boolean,
}
_OAUTH = {
    'home_url': _origin, 'redirect_url_prefix': _choices('/resetPassword', '/unlockAccount'),
    'user_identifier_mapping': _KEEP,
}
_REALM_SCHEMA = {'label': _display_name, 'ldap': _LDAP, 'oauth': _OAUTH,
                 'providers': _list(_auth_provider), 'directory_login': _boolean,
                 'recovery': _KEEP, 'notifications': _KEEP}
_TARGET_SCHEMA = {'host': _host, 'port': _LDAP['port'], 'read_hosts': _LDAP['read_hosts']}
def _sms_provider(value):
    from utils.config.sms_provider_contracts import sms_provider_extensions

    return isinstance(value, str) and (value == 'mock' or value in sms_provider_extensions())


_PUBLIC = {
    'app': {'title': _display_name, 'secret_key': _KEEP, 'debug': _boolean,
            'allowed_hosts': _list(_allowed_host), 'trust_proxy_headers': _boolean,
            'landing_page': _choices('index', 'auth'), 'auto_redirect_in_office_clients': _boolean,
            'auto_redirect_in_mobile': _boolean},
    'ldap': _LDAP, 'auth': _AUTH, 'oauth': _OAUTH, 'realms': _REALMS,
    'branding': {'name': _display_name, 'title_mode': _choices('auto', 'service', 'domain', 'organization', 'custom')},
    'network': {'proxy': {'enabled': _boolean, 'http_proxy': _KEEP, 'https_proxy': _KEEP,
                          'proxy_username': _KEEP, 'proxy_password': _KEEP}},
    'cache': {'backend': _choices('memory', 'redis', 'file', 'database'), 'redis': {'url': _KEEP}},
    'control': {'enabled': _boolean, 'managed_config': _boolean, 'database': _KEEP},
    'sms': {'enabled': _boolean, 'provider': _sms_provider},
    'notifications': _KEEP, 'recovery': _KEEP, 'security': _KEEP, 'mfa': _KEEP,
}


def _copy_rules(rule):
    return {name: _copy_rules(child) for name, child in rule.items()} if isinstance(rule, dict) else rule


def _plugin_deployment_rules(kind, providers):
    public_checks = {'identifier': _identifier, 'origin': _origin}
    rules = {}
    for name, adapter in providers.items():
        attributes = vars(adapter)
        plugin = attributes.get('__plugin__')
        if (not isinstance(plugin, Plugin) or (plugin.kind, plugin.id) != (kind, name)
                or 'deploymentPatch' not in plugin.manifest):
            continue
        declaration = plugin.manifest['deploymentPatch']
        if declaration is None:
            rules[name] = _KEEP
            continue
        if type(declaration) is not dict:
            continue
        extension = attributes.get('config_extension')
        fields = (*extension.fields, *extension.realm_fields) if extension else ()
        protected = {field.path.split('.', 1)[0] for field in fields if field.secret}
        section = {}
        for field, policy in declaration.items():
            if not isinstance(field, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,62}', field):
                continue
            if policy is None or field in protected:
                section[field] = _KEEP
            elif type(policy) is str and policy in public_checks:
                section[field] = public_checks[policy]
            elif type(policy) is list and policy and all(map(_display_name, policy)):
                section[field] = _choices(*policy)
        if section:
            rules[name] = section
    return rules


def _declared_rule(field):
    def check(value):
        if not _valid(field, value):
            return False
        if field.kind in ('text', 'choice'):
            return _display_name(value)
        if field.kind in ('choices', 'string_list'):
            return _list(_display_name)(value)
        if field.kind == 'integer_list':
            return len(value) <= 100
        return field.kind in ('integer', 'boolean')

    return check


def _deployment_rules(data):
    from utils.sms.factory import _RESERVED_SECTIONS

    rules = _copy_rules(_PUBLIC)
    realm_rules = {}
    try:
        declared = tuple(deployment_fields(data))
    except ConfigurationError:
        raise DeploymentChangeError('当前部署的配置结构无效。') from None
    for field in declared:
        parts = field.path.split('.')
        scoped = parts[2:] if parts[0] == 'realms' else parts
        # Provider deployment permissions come from the registered plugin manifest.
        if scoped[0] == 'oauth_providers' or (len(scoped) >= 2 and scoped[0] == 'sms'
                                             and scoped[1] not in _RESERVED_SECTIONS):
            continue
        if parts[0] == 'realms':
            section = realm_rules.setdefault(parts[1], _copy_rules(_REALM_SCHEMA))
        else:
            section = rules
        for name in scoped[:-1]:
            if section.get(name) is _KEEP:
                section[name] = {}
            section = section.setdefault(name, {})
            if not isinstance(section, dict):
                break
        else:
            section.setdefault(scoped[-1], _declared_rule(field))
    return rules, realm_rules


def _digest(key, purpose, data):
    return hmac.new(key, b'sspp.deployment-changes.v1\0' + purpose + b'\0' + data, hashlib.sha256).hexdigest()


def _read_raw(path, message):
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0))
        with os.fdopen(descriptor, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError
            data = stream.read(MAX_PATCH_BYTES + 1)
        if len(data) > MAX_PATCH_BYTES:
            raise ValueError
        return data
    except (OSError, ValueError):
        raise DeploymentChangeError(message) from None


@sensitive_variables()
def _source():
    message = '无法读取当前部署的原始 YAML。'
    try:
        path = Path(getattr(settings, 'CONFIG_FILE', None) or config_path(os.environ))
        raw = _read_raw(path, message)
        data = load_yaml_mapping(raw.decode('utf-8-sig'), **_OPTIONS)
        key = settings.SECRET_KEY.encode('utf-8')
        if not key:
            raise ValueError
    except ConfigYamlError as error:
        raise DeploymentChangeError(f'无法载入当前部署。{error} 请改用本地原文件。') from None
    except (ImproperlyConfigured, AttributeError, TypeError, ValueError):
        raise DeploymentChangeError(message) from None
    return path, raw, data, key


@sensitive_variables()
def _project(data, key, fingerprint, *, legacy=False):
    editable = {}
    containers = {}
    rules, realm_rules = (_PUBLIC, {}) if legacy else _deployment_rules(data)
    authentication = _plugin_deployment_rules('authentication', _providers('oauth'))
    sms = _plugin_deployment_rules('sms', _providers('sms'))
    # Both wire formats retain the provider paths and preservation markers.
    rules = {**rules, 'oauth_providers': authentication, 'sms': {**sms, **rules['sms']}}

    def marker(path):
        location = json.dumps(path, separators=(',', ':')).encode('ascii')
        return _MARKER + _digest(key, b'path', fingerprint.encode('ascii') + b'\0' + location)

    def walk(value, rule, display_path, source_path):
        if isinstance(value, dict) and rule is _REALMS:
            realms = {}
            for index, (name, item) in enumerate(value.items(), 1):
                label = f'realm-{index}'
                realm_rule = {**realm_rules.get(name, _REALM_SCHEMA), 'oauth_providers': authentication}
                realms[label] = walk(item, realm_rule,
                                     (*display_path, label), (*source_path, name))
            return realms
        if isinstance(value, list) and rule is _TARGETS:
            return [
                walk(item, _TARGET_SCHEMA, (*display_path, index), (*source_path, index))
                for index, item in enumerate(value)
            ]
        if isinstance(value, dict) and isinstance(rule, dict):
            containers[display_path] = (source_path, rule)
            output = {
                name: walk(item, rule[name], (*display_path, name), (*source_path, name))
                for name, item in value.items() if name in rule
            }
            if value.keys() - rule.keys():
                output[_PRESERVED] = marker((*display_path, _PRESERVED))
            return output
        if callable(rule) and rule(value):
            editable[display_path] = (source_path, rule)
            return value
        return marker(display_path)

    return walk(data, rules, (), ()), editable, containers


@sensitive_variables()
def build_deployment_patch():
    """Return the redacted view of the deployment file configured for this process."""
    _, raw, data, key = _source()
    fingerprint = _digest(key, b'baseline', raw)
    projection, _, _ = _project(data, key, fingerprint)
    document = {'kind': _KIND, 'source_fingerprint': fingerprint, 'configuration': projection}
    result = yaml.safe_dump(document, allow_unicode=True, sort_keys=False)
    if len(result.encode('utf-8')) > MAX_PATCH_BYTES:
        raise DeploymentChangeError('当前部署的变更文件超出编辑大小限制。')
    return result


@sensitive_variables()
def load_deployment_patch(text):
    """Validate the transport envelope without opening a local file."""
    try:
        change = load_yaml_mapping(text, **_OPTIONS)
        if (set(change) != {'kind', 'source_fingerprint', 'configuration'}
                or change['kind'] not in DEPLOYMENT_CHANGE_KINDS
                or not isinstance(change['source_fingerprint'], str)
                or not _FINGERPRINT.fullmatch(change['source_fingerprint'])
                or not isinstance(change['configuration'], dict)):
            raise ValueError
    except ConfigYamlError as error:
        raise DeploymentChangeError(str(error)) from None
    except (TypeError, ValueError):
        raise DeploymentChangeError('变更文件格式无效。') from None
    return change


@sensitive_variables()
def _merge(text):
    change = load_deployment_patch(text)
    path, raw, data, key = _source()
    fingerprint = _digest(key, b'baseline', raw)
    if not hmac.compare_digest(change['source_fingerprint'], fingerprint):
        raise DeploymentChangeError('部署原件或签名密钥已变化，请重新载入当前部署。')
    legacy = change['kind'] == _LEGACY_KIND
    projection, editable, containers = _project(data, key, fingerprint, legacy=legacy)
    result = _apply_projection(data, change['configuration'], projection, editable, {} if legacy else containers)
    baseline, candidate = ConfigManager(), ConfigManager()
    baseline._config, candidate._config = data, result
    try:
        validate_login_transition(baseline, candidate)
    except ConfigurationError as exc:
        raise DeploymentChangeError(f'{exc.field} · 请保留至少一种员工登录方式。') from None
    try:
        validate_extension_destination_changes(baseline, candidate, {}, tuple(managed_extension_fields(baseline)))
    except ConfigurationError:
        raise DeploymentChangeError('扩展凭据的使用目标已变化。请在部署端更新完整 YAML 中的目标和凭据。') from None
    return path, raw, result


@sensitive_variables()
def _apply_projection(data, changes, projection, editable, containers):
    result = deepcopy(data)

    def target_at(path):
        target = result
        for name in path:
            target = target[name]
        return target

    def validate_added(value, rule):
        if callable(rule) and rule(value):
            return
        if isinstance(value, dict) and isinstance(rule, dict) and value and value.keys() <= rule.keys():
            for name, item in value.items():
                validate_added(item, rule[name])
            return
        raise DeploymentChangeError('新增项目须使用可公开配置的字段和有效值。')

    def apply(original, proposed, display_path=()):
        if display_path in editable:
            source_path, check = editable[display_path]
            if not check(proposed):
                raise DeploymentChangeError('公开字段的值无效，请按原字段类型填写。')
            target_at(source_path[:-1])[source_path[-1]] = proposed
            return
        if isinstance(original, dict):
            if not isinstance(proposed, dict):
                raise DeploymentChangeError('变更文件的分层或字段已变化，请保留原有路径。')
            if proposed.keys() != original.keys():
                if display_path not in containers:
                    raise DeploymentChangeError('变更文件的分层或字段已变化，请保留原有路径。')
                source_path, rules = containers[display_path]
                target = target_at(source_path)
                for name in (name for name in original if name not in proposed):
                    if (*display_path, name) not in editable:
                        raise DeploymentChangeError('请保留原有分组、保留标记和脱敏字段。')
                    target.pop(name)
                for name, value in proposed.items():
                    if name not in original:
                        validate_added(value, rules.get(name))
                        target[name] = value
            for name, value in original.items():
                if name in proposed:
                    apply(value, proposed[name], (*display_path, name))
            return
        if isinstance(original, list):
            if not isinstance(proposed, list) or len(proposed) != len(original):
                raise DeploymentChangeError('变更文件的目录连接组合数量已变化，请保留原有条目。')
            for index, value in enumerate(original):
                apply(value, proposed[index], (*display_path, index))
            return
        if not isinstance(proposed, str) or not proposed.isascii() or not hmac.compare_digest(original, proposed):
            raise DeploymentChangeError('保留标记已修改，请按原路径保留。')

    apply(projection, changes)
    return result


@sensitive_variables()
def validate_deployment_patch(text, *, covered_paths=()):
    """Verify an edit against the current redacted projection without expanding it."""
    _, raw, candidate = _merge(text)
    if not covered_paths:
        return []
    deployed = load_yaml_mapping(raw.decode('utf-8-sig'), **_OPTIONS)
    missing = object()

    def comparable_value(data, path):
        value = ConfigManager._lookup(data, path, missing)
        return missing if value is missing else json.dumps(value, sort_keys=True)

    changed = []
    for path in sorted(covered_paths):
        parts = path.split('.')
        if comparable_value(deployed, parts) != comparable_value(candidate, parts):
            changed.append(path)
    return changed


@sensitive_variables()
def write_deployment_candidate(changes, destination):
    """Validate a patch and create a new owner-only file without replacing any file."""
    raw_patch = _read_raw(Path(changes), '无法读取部署变更文件。')
    try:
        patch_text = raw_patch.decode('utf-8-sig')
    except UnicodeError:
        raise DeploymentChangeError('变更文件格式无效。') from None
    source, baseline, candidate = _merge(patch_text)

    try:
        # Runtime validation may expand credentials; only dump the separate raw tree.
        preflight = ConfigManager()
        preflight._config = _replace_env_vars(deepcopy(candidate), os.environ)
        preflight.validate()
        build_runtime_settings(preflight, os.environ)
        content = yaml.safe_dump(candidate, allow_unicode=True, sort_keys=False)
    except Exception:
        raise DeploymentChangeError('候选配置未通过部署启动检查。') from None

    if len(content.encode('utf-8')) > MAX_PATCH_BYTES:
        raise DeploymentChangeError('候选文件超出部署 YAML 大小限制。')
    output = Path(destination)
    temporary = None
    try:
        descriptor, temporary = tempfile.mkstemp(prefix='.sspp-candidate-', dir=output.parent)
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as stream:
            if hasattr(os, 'fchmod'):
                os.fchmod(stream.fileno(), 0o600)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if not hmac.compare_digest(baseline, _read_raw(source, '无法重新核对部署原件。')):
            raise DeploymentChangeError('部署原件已变化，请重新载入当前部署。')
        os.link(temporary, output)
    except OSError:
        raise DeploymentChangeError('无法创建候选文件，请使用当前不存在的输出路径。') from None
    finally:
        if temporary is not None:
            os.unlink(temporary)
