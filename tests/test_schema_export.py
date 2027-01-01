import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import yaml
from jsonschema import Draft7Validator

from utils.config.config_manager import ConfigurationError
from utils.config.schema_catalog import DRAFT7, schema_documents
from utils.config.schema_export import build_config_schema, validate_config_shape


_CONF = Path(__file__).resolve().parents[1] / 'conf'


class ConfigSchemaTests(TestCase):
    def test_export_matches_current_declarations_and_accepts_both_examples(self):
        schema = build_config_schema()
        self.assertEqual(schema['$schema'], DRAFT7)
        self.assertEqual(json.loads((_CONF / 'config.schema.json').read_text(encoding='utf-8')), schema)
        Draft7Validator.check_schema(schema)
        for filename in ('config.yaml.example', 'config.en.yaml.example'):
            with self.subTest(filename=filename):
                config = yaml.safe_load((_CONF / filename).read_text(encoding='utf-8'))
                self.assertTrue(Draft7Validator(schema).is_valid(config))
                validate_config_shape(config)

    def test_validation_uses_scoped_paths_and_omits_rejected_values(self):
        for candidate, path in (
            ({'ldap': {'port': -1}}, 'ldap.port'),
            ({'realms': {'east': {'ldap': {'port': 65536}}}}, 'realms.east.ldap.port'),
            ({'mfa': {'radius': {'port': 1812.0}}}, 'mfa.radius.port'),
            ({'control': {'database': {'port': True}}}, 'control.database.port'),
            ({'app': {'secret_key': ['fixture-sensitive-value']}}, 'app.secret_key'),
            ({'realms': {'site.invalid': {}}}, 'realms'),
            ({'realms': {1: {}}}, 'realms'),
            ({'app': {'debug': 'arbitrary text'}}, 'app.debug'),
        ):
            with self.subTest(path=path), self.assertRaises(ConfigurationError) as raised:
                validate_config_shape(candidate)
            self.assertEqual(raised.exception.field, path)
            self.assertNotIn('fixture-sensitive-value', str(raised.exception))

    def test_document_accepts_environment_references_and_dynamic_extensions(self):
        candidate = {
            'app': {'debug': '${SSPP_DEBUG:false}'},
            'auth': {'providers': ['local_plugin']},
            'ldap': {'type': 'custom_ldap', 'port': '${SSPP_LDAP_PORT:636}'},
            'sms': {'provider': 'another_sms_adapter'},
            'realms': {'north': {'providers': ['local_plugin'], 'oauth_providers': {
                'local_plugin': {'access_key': '${SSPP_PLUGIN_KEY}'},
            }}},
            'extensions': {'third_party': {'custom_list': [{'a': 3}]}},
        }
        validate_config_shape(candidate)
        with self.assertRaises(ConfigurationError) as raised:
            validate_config_shape(candidate, allow_environment=False)
        self.assertEqual(raised.exception.field, 'app.debug')

    def test_document_preserves_plugin_declared_sdk_id_variants(self):
        def sdk_id(schema):
            return schema['properties']['sms']['properties']['tencent']['properties']['sdk_app_id']

        declared = sdk_id(schema_documents()['sms.tencent']['dataSchema'])
        exported = sdk_id(build_config_schema(allow_environment=False))
        self.assertEqual(exported['oneOf'], declared['oneOf'])
        for value in ('1400000000', 1400000000, '${SSPP_SMS_TENCENT_SDK_APP_ID}'):
            with self.subTest(value=value):
                validate_config_shape({'sms': {'tencent': {'sdk_app_id': value}}})
        for value in (0, True, ['1400000000']):
            with self.subTest(value=value), self.assertRaises(ConfigurationError):
                validate_config_shape({'sms': {'tencent': {'sdk_app_id': value}}})

    def test_startup_shape_preserves_inactive_values_and_existing_limits(self):
        candidate = {
            'app': {'secret_key': 'literal-${IN_SOURCE}'},
            'auth': {'provider': None, 'directory_login': True},
            'ldap': {'port': 80000},
            'password_policy': {'min_length': 4, 'max_length': 7},
            'mock': {'enabled': False, 'email': {'failure_rate': 'unused'}},
        }
        validate_config_shape(candidate, allow_environment=False, profile='runtime')
        candidate['auth']['providers'] = 'wrong-shape'
        with self.assertRaises(ConfigurationError) as raised:
            validate_config_shape(candidate, allow_environment=False, profile='runtime')
        self.assertEqual(raised.exception.field, 'auth.providers')

    def test_export_uses_declarations_and_no_environment_values(self):
        with patch.dict('os.environ', {'DJANGO_SECRET_KEY': 'fixture-private-runtime-value'}):
            schema = build_config_schema()
        self.assertNotIn('fixture-private-runtime-value', json.dumps(schema))
        password = schema['properties']['ldap']['properties']['login_password']
        self.assertTrue(password['writeOnly'])
        self.assertNotIn('default', password)

        deployment = schema_documents()['deployment']
        fields = deployment['uiSchema']['fields']
        self.assertTrue(fields['app.secret_key']['secret'])
        self.assertTrue(fields['sms.http.auth_secret']['secret'])
        self.assertGreaterEqual(len(fields), 105)
