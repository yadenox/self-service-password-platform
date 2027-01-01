"""Load the configuration declared by an installed office notification plugin."""

import re
from dataclasses import replace
from inspect import signature

from jsonschema import Draft7Validator
from referencing import Registry

from utils.config.extensions import ConfigExtension, is_deferred_callback
from utils.config.provider_locale import localize_extension
from utils.config.schema_catalog import field_from_declaration, validate_field
from utils.config.schema_manifest import DRAFT7, check_plugin_schema, plugin_owns_schema


_NAME = re.compile(r'[a-z][a-z0-9_-]*')
_RECIPIENT = 'recipient_attribute'


def _has_reference(value):
    if isinstance(value, dict):
        return '$ref' in value or any(map(_has_reference, value.values()))
    return isinstance(value, list) and any(map(_has_reference, value))


def _has_write_only(value):
    if isinstance(value, dict):
        return value.get('writeOnly') is True or any(map(_has_write_only, value.values()))
    return isinstance(value, list) and any(map(_has_write_only, value))


def _field_validator(callback):
    if not callable(callback) or is_deferred_callback(callback):
        raise ValueError('Notification field validation must be synchronous.')
    signature(callback).bind(None)
    return callback


def _binding(fields, required, metadata):
    public = {field.path for field in fields if not field.secret and not field.read_only
              and field.kind in ('text', 'choice', 'integer')}
    secrets = [field for field in fields if field.secret]
    if secrets:
        scope = secrets[0].credential_targets
        if 'identity_fields' in metadata or any(
            field.credential_targets != scope or field.read_only or not field.required_on_target_change
            or field.allow_default_target for field in secrets
        ):
            raise ValueError('Notification credentials must share protected destination fields.')
    else:
        identity = metadata.get('identity_fields', [])
        if not isinstance(identity, list) or not all(isinstance(name, str) for name in identity):
            raise ValueError('Invalid notification destination fields.')
        scope = tuple(identity)
    if not scope or len(set(scope)) != len(scope) or not set(scope) <= public:
        raise ValueError('Notification destinations must be editable public fields in the same section.')
    return scope, required | set(scope) | {field.path for field in secrets}


def office_message_schema(plugin, extension, *, shared_oauth, recipient_validator):
    directory = plugin.path.resolve()
    source = (directory / 'schema.json').resolve()
    if source.parent != directory:
        raise ValueError('The notification schema must be shipped with the plugin.')
    document = check_plugin_schema(plugin)
    section = f'notifications.office.{plugin.id}'
    schema = document['dataSchema']
    if document.get('id') != section or schema.get('$schema') != DRAFT7 or _has_reference(schema):
        raise ValueError('Use a self-contained notification schema.')
    group = schema['properties']['notifications']['properties']['office']['properties'][plugin.id]
    properties = group['properties']
    declarations = document['uiSchema']['fields']
    prefix = section + '.'
    if (group.get('type') != 'object' or _RECIPIENT not in properties or
            set(declarations) != {prefix + name for name in properties} or
            not all(_NAME.fullmatch(name) for name in properties)):
        raise ValueError('Declare all notification settings as fields in their own section.')

    metadata = document.get('provider', {})
    if not isinstance(metadata, dict) or set(metadata) - {'identity_fields', 'oauth_credentials'}:
        raise ValueError('Invalid notification configuration metadata.')
    declared_required = frozenset(group.get('required', ()))
    if not declared_required <= properties.keys() or _RECIPIENT in declared_required:
        raise ValueError('Invalid required notification settings.')
    callbacks = extension.field_validators
    if not isinstance(callbacks, dict) or not callbacks.keys() <= properties.keys() - {_RECIPIENT}:
        raise ValueError('Notification validators must refer to settings in their own section.')

    label = plugin.manifest.get('label', extension.label or plugin.id)
    fields = []
    for path, ui in declarations.items():
        name = path.removeprefix(prefix)
        rule = properties[name]
        raw_targets = ui.get('credential_targets', [])
        if (not isinstance(raw_targets, list) or not all(isinstance(target, str) and target.startswith(prefix)
                                                       for target in raw_targets) or
                raw_targets and not rule.get('writeOnly') or rule.get('writeOnly') and 'default' in rule or
                any(map(_has_write_only, rule.values())) or
                ui.get('dynamic_kind') or ui.get('dynamic_choices') or ui.get('dynamic_default')):
            raise ValueError('Invalid notification field credentials or type.')
        validator = recipient_validator if name == _RECIPIENT else None
        if name in callbacks:
            validator = _field_validator(callbacks[name])
        item = field_from_declaration(path, rule, ui, instance_path=name, validator=validator,
                                      credential_targets=tuple(target.removeprefix(prefix) for target in raw_targets),
                                      group=ui.get('group', f'办公消息 · {label} ({plugin.id})'),
                                      category='notifications', deployment_editable=False)
        if item.secret and item.kind not in ('text', 'textarea'):
            raise ValueError('Notification credentials must use a write-only text field.')
        if item.default is not None and not validate_field(item, item.default):
            raise ValueError('Invalid notification setting default.')
        fields.append(item)

    if not plugin_owns_schema(plugin):
        localized = localize_extension(ConfigExtension(label, fields=tuple(fields)), source=source, section=section,
                                       field_keys=declarations)
        fields = localized.fields
    recipient = next(field for field in fields if field.path == _RECIPIENT)
    if recipient.secret or recipient.read_only or recipient.kind != 'text':
        raise ValueError('The notification recipient attribute must be a public text setting.')
    fields = tuple(field for field in fields if field.path != _RECIPIENT)
    oauth_credentials = metadata.get('oauth_credentials')
    if shared_oauth:
        if ('identity_fields' in metadata or not isinstance(oauth_credentials, dict)
                or not oauth_credentials or any(not isinstance(name, str) or not _NAME.fullmatch(name)
                                                 or kind not in ('text', 'integer')
                                                 for name, kind in oauth_credentials.items())
                or any(field.secret or field.path in oauth_credentials or field.path in ('corp_id', 'tenant_key')
                       for field in fields)):
            raise ValueError('Invalid shared application credentials for this notification provider.')
        scope, required = (), declared_required
    else:
        if 'oauth_credentials' in metadata:
            raise ValueError('Independent notification providers cannot read authentication credentials.')
        scope, required = _binding(fields, declared_required, metadata)

    return replace(extension, label=label, capabilities=frozenset(plugin.capabilities),
                   credential_fields=fields, scope_fields=scope, _recipient_field=recipient,
                   _required_fields=frozenset(required), _oauth_credentials=tuple((oauth_credentials or {}).items()),
                   _configuration_validator=Draft7Validator(group, registry=Registry()).is_valid)
