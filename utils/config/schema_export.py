"""Compose an offline Draft 7 schema from deployment and extension declarations."""

import json
from copy import deepcopy
from functools import lru_cache

from jsonschema import Draft7Validator, validators
from referencing import Registry

from utils.config.config_manager import ConfigManager, ConfigurationError, _ENV_REFERENCE, _REALM_NAME
from utils.config.realms import use_realm
from utils.config.schema_catalog import DRAFT7, field_schema, schema_documents


_OPEN_CHOICES = {
    'approvals.realms', 'auth.providers', 'ldap.type', 'login.order', 'login.primary', 'providers', 'sms.provider',
    'notifications.approvals.channels',
}
_OBJECT = {'type': 'object'}
_REALM_PATTERN = '^' + _REALM_NAME.pattern.removesuffix(r'\Z') + r'(?![\s\S])'
_ENV_VALUE = {'type': 'string', 'pattern': _ENV_REFERENCE.pattern}
_ANNOTATIONS = {'title', 'description', 'writeOnly', 'readOnly', 'examples', 'default'}
_INTEGER = validators.extend(
    Draft7Validator,
    type_checker=Draft7Validator.TYPE_CHECKER.redefine('integer', lambda _checker, value: type(value) is int),
)


def _put(schema, path, rule, *, replace=False):
    *parents, key = path.split('.')
    for parent in parents:
        schema = schema.setdefault('properties', {}).setdefault(parent, {'type': 'object'})
    properties = schema.setdefault('properties', {})
    if replace or key not in properties:
        properties[key] = rule


def _find(schema, path):
    for part in path.split('.'):
        schema = schema.get('properties', {}).get(part, {})
    return schema


def _managed_fields(*, realms=False):
    from utils.config.managed import managed_fields

    baseline = ConfigManager()
    baseline._config = {'app': {'allowed_hosts': []}}
    if realms:
        baseline._config['realms'] = {'default': {}}
    # The schema depends on trusted declarations and a synthetic shape only.
    with use_realm('default', config=baseline):
        return managed_fields(baseline)


def _managed_rule(field, path, alternatives):
    # The form selects a variant for its current value. The IDE accepts all declared variants.
    rule = deepcopy(alternatives[path]) if path in alternatives else field_schema(field)
    if path in _OPEN_CHOICES:
        scalar = rule.get('items', rule)
        choices = scalar.pop('enum', [])
        scalar.pop('not', None)
        if choices:
            scalar['examples'] = choices
    if field.secret:
        # Providers may be staged with an empty secret until the service is enabled.
        rule.pop('writeOnly', None)
        rule = {'writeOnly': True, 'anyOf': [rule, {'const': ''}]}
    return {'title': field.label, **rule}


def _provider_rule(declaration):
    if declaration.kind == 'identifier':
        return {'type': ['string', 'integer']}
    if declaration.kind == 'string_list':
        return {'type': 'array', 'items': {'type': 'string'}}
    return {'type': 'string'}


def _provider_fields(schema):
    from utils.oauth.factory import OAuthFactory

    for name, login in sorted(OAuthFactory.login_providers().items()):
        for field in login.required:
            path = f'oauth_providers.{name}.{field.name}'
            existing = _find(schema, path)
            _put(schema, path, {**existing, 'title': field.label, **_provider_rule(field)}, replace=True)


def _optional_deployment_shapes(schema):
    # Confirmed alternatives already supported by the deployment parsers.
    for path in ('notifications.expiry.sms.upcoming_template_id',
                 'notifications.expiry.sms.expired_template_id', 'notifications.expiry.sms.test_template_id',
                 'recovery.personal_contact_sms_notice_template'):
        existing = _find(schema, path)
        _put(schema, path, {**existing, 'type': ['string', 'integer']}, replace=True)
    recovery_method = {'type': 'string', 'examples': ['email', 'sms', 'totp', 'recovery_code', 'passkey']}
    for operation in ('reset', 'unlock'):
        path = f'recovery.{operation}'
        _put(schema, path, {**_find(schema, path), 'type': 'array', 'items': {
            'anyOf': [recovery_method, {'type': 'array', 'items': recovery_method}],
        }}, replace=True)


def _realm_rule(schema, item_schema, alternatives):
    for path in ('ldap', 'oauth_providers', 'oauth.user_identifier_mapping', 'recovery',
                 'notifications.expiry.base_dn', 'notifications.approvals'):
        value = _find(schema, path)
        if value:
            _put(item_schema, path, deepcopy(value))
    for field in _managed_fields(realms=True):
        if field.path.startswith('realms.default.'):
            path = field.path.removeprefix('realms.default.')
            _put(item_schema, path, _managed_rule(field, path, alternatives))
    _provider_fields(item_schema)
    return _realm_map(item_schema)


def _realm_map(item_schema):
    return {'type': 'object', 'minProperties': 1, 'propertyNames': {'type': 'string', 'pattern': _REALM_PATTERN},
            'additionalProperties': item_schema}


def _runtime_schema(deployment):
    # Deployment code may ignore inactive sections. Keep startup shape validation
    # limited to unconditionally read structures and leave conditional values to it.
    schema = {'$schema': DRAFT7, 'type': 'object'}
    for path in ('app.secret_key', 'auth.provider'):
        _put(schema, path, deepcopy(_find(deployment, path)))
    _put(schema, 'app.title', {'type': 'string'})
    _put(schema, 'auth.directory_login', {'type': 'boolean'})
    _put(schema, 'auth.providers', {'type': 'array', 'items': {'type': 'string'}})
    _put(schema, 'password_policy.min_length', {'type': 'integer', 'minimum': 1})
    _put(schema, 'recovery', dict(_OBJECT))
    _put(schema, 'realms', _realm_map({'type': 'object', 'properties': {
        'label': {'type': 'string'}, 'providers': {'type': 'array', 'items': {'type': 'string'}},
        'directory_login': {'type': 'boolean'}, **{section: dict(_OBJECT) for section in (
            'ldap', 'oauth_providers', 'oauth', 'recovery',
        )},
    }}))
    return schema


def _allow_environment(rule):
    adjusted = dict(rule)
    if isinstance(rule.get('properties'), dict):
        adjusted['properties'] = {key: _allow_environment(value) for key, value in rule['properties'].items()}
    for key in ('items', 'additionalProperties'):
        if isinstance(rule.get(key), dict):
            adjusted[key] = _allow_environment(rule[key])
    if 'anyOf' in rule:
        adjusted['anyOf'] = [_allow_environment(value) for value in rule['anyOf']]
    kind = rule.get('type')
    kinds = (kind,) if isinstance(kind, str) else kind or ()
    scalar_alternatives = 'oneOf' in rule and all(
        isinstance(alternative, dict) and alternative.get('type') in ('string', 'integer', 'number', 'boolean')
        for alternative in rule['oneOf']
    )
    needs_placeholder = 'string' not in kinds or adjusted.keys() - _ANNOTATIONS - {'type'}
    if scalar_alternatives or (kinds and not {'array', 'object'}.intersection(kinds) and needs_placeholder):
        annotations = {key: adjusted.pop(key) for key in adjusted.keys() & _ANNOTATIONS}
        return {**annotations, 'anyOf': [adjusted, _ENV_VALUE]}
    return adjusted


@lru_cache(maxsize=1)
def _deployment_schema():
    return schema_documents()['deployment']['dataSchema']


def _keep_properties(schema, path, allowed):
    properties = _find(schema, path).get('properties', {})
    for key in properties.keys() - allowed:
        del properties[key]


def _document_base(deployment):
    from utils.ldap.factory import LDAPFactory
    from utils.mfa_otp import _DEFAULT_PROVIDER, _SECTION, otp_provider_statuses
    from utils.oauth.factory import OAuthFactory
    from utils.sms.factory import SMSFactory, _RESERVED_SECTIONS

    schema = {'title': 'Account Self-Service configuration', **deepcopy(deployment)}
    # The deployment fragments retain compatibility details for installed adapters.
    _keep_properties(schema, 'sms', set(SMSFactory.list_providers()) | _RESERVED_SECTIONS)
    _keep_properties(schema, 'ldap', set(LDAPFactory.get_supported_types()) | {
        'managed_targets', 'search_attributes', 'security',
    })
    _keep_properties(schema, 'oauth_providers', OAuthFactory.login_providers().keys())
    if not any(item['id'] == _DEFAULT_PROVIDER and item['status'] == 'available' for item in otp_provider_statuses()):
        _keep_properties(schema, _SECTION, {'enabled', 'provider', 'providers'})
    return schema


def build_config_schema(*, allow_environment=True, profile='document'):
    """Return an editor schema or the compatibility subset used during startup."""
    deployment = _deployment_schema()
    if profile == 'runtime':
        schema = _runtime_schema(deployment)
    elif profile == 'document':
        schema = _document_base(deployment)
        alternatives = {
            path: _find(document['dataSchema'], path)
            for document in schema_documents().values()
            for path, ui in document['uiSchema']['fields'].items()
            # OAuth fields are projected separately from the registered login declarations.
            if ui.get('dynamic_kind') and not path.startswith('oauth_providers.')
        }
        for field in _managed_fields():
            _put(schema, field.path, _managed_rule(field, field.path, alternatives))
        _provider_fields(schema)
        _optional_deployment_shapes(schema)
        _put(schema, 'realms', _realm_rule(schema, {'type': 'object'}, alternatives))
    else:
        raise ValueError(f'Unknown configuration schema profile: {profile}')
    return _allow_environment(schema) if allow_environment else schema


@lru_cache(maxsize=4)
def _validator(serialized):
    return _INTEGER(json.loads(serialized), registry=Registry())


def validate_config_shape(mapping, *, allow_environment=True, profile='document'):
    """Raise a field-specific error without including the rejected value."""
    schema = build_config_schema(allow_environment=allow_environment, profile=profile)
    error = next(_validator(json.dumps(schema, sort_keys=True)).iter_errors(mapping), None)
    if error is not None:
        field = '.'.join(map(str, error.absolute_path)) or 'configuration.yaml'
        raise ConfigurationError(field, '此项不符合配置结构或取值范围。') from None
