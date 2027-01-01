"""Check installed plugin packages without loading the deployment configuration."""

import json
import os
import sys
from pathlib import Path

from utils import plugins


_ENVIRONMENT = {
    'PATH', 'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'LANG', 'LC_ALL', 'LC_CTYPE',
}
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def prepare_plugin_check_cli():
    """Discard deployment environment values and guard this CLI process."""
    configured_paths = {
        os.path.normcase(os.path.realpath(path))
        for name in ('APP_CONFIG_FILE', 'APP_LOGGING_CONFIG_FILE')
        if (path := os.environ.get(name)) and '\x00' not in path
    }
    for key in tuple(os.environ):
        if key not in _ENVIRONMENT:
            del os.environ[key]

    def guard(event, args):
        if event.startswith(('socket.', 'sqlite3.')) or event in {'subprocess.Popen', 'os.system'}:
            raise PermissionError('Plugin checks require offline registration.')
        if event == 'open':
            path, _, flags = args
            if flags & _WRITE_FLAGS:
                raise PermissionError('Plugin checks require read-only registration.')
            if isinstance(path, (str, bytes)):
                location = Path(os.fsdecode(path))
                name = location.name.lower()
                if (name == '.env' or name.startswith('.env.')
                        or (name.startswith('config.') and name.endswith(('.yaml', '.yml')))
                        or (configured_paths and os.path.normcase(os.path.realpath(location)) in configured_paths)):
                    raise PermissionError('Deployment configuration is unavailable in plugin checks.')

    sys.addaudithook(guard)


def _registered(kind):
    if kind == 'authentication':
        from utils.oauth.factory import OAuthFactory

        return OAuthFactory._providers.keys() - OAuthFactory.rejected.keys()
    if kind == 'sms':
        from utils.sms.factory import SMSFactory

        return set(SMSFactory.list_providers()) - SMSFactory.rejected.keys()
    if kind == 'notifications':
        from apps.password_manager.office_notifications import office_message_adapters

        return office_message_adapters().keys()
    if kind == 'directory':
        from utils.ldap.factory import LDAPFactory

        return set(LDAPFactory.get_supported_types()) - LDAPFactory.rejected.keys()
    if kind == 'mfa':
        from utils.mfa_otp import otp_provider_statuses

        return {row['id'] for row in otp_provider_statuses() if row['status'] == 'available'}
    from utils.i18n.locale_plugins import locale_plugins

    return {pack.id for pack in locale_plugins()}


def _package_resource(plugin, *parts):
    candidate = plugin.path.joinpath(*parts)
    if not candidate.resolve().is_relative_to(plugin.path):
        raise ValueError('The resource is outside its plugin.')
    return candidate


def _check_example(plugin):
    from utils.config.yaml_input import MAX_NATIVE_YAML_BYTES, load_yaml_mapping

    path = _package_resource(plugin, 'config.yaml.example')
    if path.exists() or path.is_symlink():
        with path.open(encoding='utf-8') as stream:
            example = load_yaml_mapping(stream.read(MAX_NATIVE_YAML_BYTES + 1), max_bytes=MAX_NATIVE_YAML_BYTES)
        if plugin.kind == 'sms' and 'sms' in example:
            from utils.config.file_transitions import _validate_environment

            _validate_environment({}, {'sms': example['sms']})


def _check_locale_pack(plugin):
    from utils.config.schema_i18n import load_messages
    from utils.i18n.locale_plugins import MAX_DICTIONARY_BYTES

    for name in ('frontend.json', 'javascript.json'):
        path = _package_resource(plugin, name)
        if path.exists() or path.is_symlink():
            with path.open('rb') as stream:
                payload = stream.read(MAX_DICTIONARY_BYTES + 1)
            if len(payload) > MAX_DICTIONARY_BYTES:
                raise ValueError('The language dictionary exceeds the size limit.')
            messages = json.loads(payload)
            if not isinstance(messages, dict) or any(not isinstance(text, str) for text in messages.values()):
                raise ValueError('Invalid language dictionary.')
    directory = _package_resource(plugin, 'schemas')
    for path in directory.glob('*.json'):
        load_messages(_package_resource(plugin, 'schemas', path.name))


def _package_issues(plugin):
    from utils.config.schema_i18n import check_plugin_locale_coverage
    from utils.config.schema_manifest import check_plugin_schema

    if plugin.kind == 'locales':
        try:
            _check_locale_pack(plugin)
        except (OSError, ValueError, RuntimeError):
            yield 'invalid_locale_resource'
        return
    try:
        document = check_plugin_schema(plugin)
    except ValueError:
        yield 'invalid_schema'
    else:
        try:
            check_plugin_locale_coverage(plugin, document)
        except ValueError:
            yield 'invalid_schema_locale'
    try:
        _check_example(plugin)
    except (OSError, ValueError, RuntimeError):
        yield 'invalid_example'


def check_plugins(*, kind=None, identifier=None):
    """Return fixed diagnostic codes keyed by kind and plugin ID."""
    from utils.config.schema_manifest import rejected_plugin_schemas

    results = {}
    for category in (kind,) if kind else plugins.KINDS:
        available = [plugin for plugin in plugins.discover(category) if identifier in (None, plugin.id)]
        for name, reason in plugins.issues(category, include_invalid_directories=identifier is None).items():
            if identifier in (None, name):
                results[f'{category}/{name}'] = (reason,)
        if available:
            try:
                registered = _registered(category)
            except (Exception, SystemExit):
                registered = ()
            for plugin in available:
                errors = list(_package_issues(plugin))
                if plugin.id not in registered:
                    errors.append('invalid_locale_catalog' if category == 'locales' else 'provider_not_registered')
                results[f'{category}/{plugin.id}'] = tuple(errors)

    if identifier and not results:
        return {f'{kind}/{identifier}': ('plugin_not_found',)}
    # The runtime schema bundle also detects collisions between different packages.
    for key in rejected_plugin_schemas():
        if key in results and 'invalid_schema' not in results[key]:
            results[key] += ('invalid_schema',)
    return results
