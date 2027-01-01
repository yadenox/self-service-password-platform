import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from django.test import SimpleTestCase

from utils.config.schema_catalog import DRAFT7, schema_documents
from utils.config.schema_manifest import (
    _load_bundle, check_plugin_schema, module_locale_path, module_metadata, schema_manifest,
    validate_plugin_schema_document,
)


class SchemaManifestTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / 'schemas'
        self.root.mkdir()
        self.category = {'id': 'site', 'order': 10, 'labelKey': 'category.site', 'icon': 'globe'}
        self.module = {'id': 'site', 'order': 10, 'topic': 'site', 'matches': ['app'],
                       'category': 'site', 'legacyCategory': 'site', 'labelKey': 'module.site',
                       'schema': 'site.json'}
        self.document = {'id': 'site', 'dataSchema': {'$schema': DRAFT7, 'type': 'object',
                                                     'properties': {'name': {'type': 'string'}}},
                         'uiSchema': {'fields': {'name': {'label': 'Name', 'kind': 'text'}}}}
        self.write('site.json', self.document)

    def write(self, filename, data):
        (self.root / filename).write_text(json.dumps(data), encoding='utf-8')

    def manifest(self, *modules):
        self.write('manifest.json', {'version': 1, 'categories': [self.category], 'modules': list(modules)})

    def test_bundled_modules_keep_their_logical_ids_and_fields(self):
        manifest = schema_manifest()
        categories = {row['id'] for row in manifest['categories']}
        self.assertIn('directory', categories)
        self.assertIn('sms', categories)
        self.assertEqual([row['order'] for row in manifest['categories']],
                         sorted(row['order'] for row in manifest['categories']))
        modules = {row['id']: row for row in manifest['modules']}
        self.assertGreater(len(modules['deployment']['schema']), 3)
        self.assertIn('directory/ldap/ad.json', modules['ldap']['schema'])
        self.assertIn('directory/ldap/openldap.json', modules['ldap']['schema'])
        self.assertEqual(modules['sms.twilio']['schema'], 'plugins/sms/twilio/schema.json')
        self.assertEqual(module_locale_path('sms.twilio', 'en').name, 'en.json')

        documents = schema_documents()
        self.assertEqual(documents.keys(), modules.keys())
        ldap = documents['ldap']['uiSchema']['fields']
        self.assertLess(list(ldap).index('ldap.ad.authentication'), list(ldap).index('ldap.openldap.authentication'))
        self.assertLess(list(ldap).index('ldap.openldap.authentication'), list(ldap).index('ldap.login_password'))
        deployment = documents['deployment']['uiSchema']['fields']
        self.assertIn('control.file_config', deployment)
        self.assertIn('mfa.radius.enabled', deployment)

    def test_modules_match_realms_aliases_and_trusted_adapter_paths(self):
        for path, topic, category, old_category in (
            ('realms.rnd.providers', 'auth', 'authentication', 'directory'),
            ('realms.rnd.label', 'label', 'directory', 'directory'),
            ('realms.rnd.oauth.user_identifier_mapping.oidc.primary', 'oauth_providers.oidc', 'oauth', 'directory'),
            ('realms.rnd.oauth_providers.partner.setting', 'oauth_providers.partner', 'oauth', 'directory'),
            ('notifications.approvals.reviewers', 'approval-notices', 'approvals', 'notifications'),
            ('notifications.office.expiry.enabled', 'notifications', 'notifications', 'notifications'),
            ('notifications.office.partner.setting', 'notifications.office.partner', 'notifications', 'notifications'),
            ('sms.http.endpoint', 'sms.http', 'sms', 'notifications'),
            ('sms.partner.setting', 'sms.partner', 'sms', 'notifications'),
            ('extensions.partner.setting', 'extensions.partner', 'extensions', 'extensions'),
        ):
            with self.subTest(path=path):
                module = module_metadata(path)
                self.assertEqual((module['topic'], module['category'], module['legacyCategory']),
                                 (topic, category, old_category))
                self.assertTrue(module['icon'])
        self.assertIsNone(module_metadata('undefined.setting'))

    def test_rejects_escaping_paths_and_schema_manifest_as_a_fragment(self):
        outside = self.root.parent / 'outside.json'
        outside.write_text(json.dumps(self.document), encoding='utf-8')
        for filename in ('../outside.json', str(outside), 'nested/../site.json', 'nested\\site.json', 'manifest.json'):
            with self.subTest(filename=filename):
                self.manifest({**self.module, 'schema': filename})
                with self.assertRaisesRegex(ValueError, 'fragment'):
                    _load_bundle(self.root)
        link = self.root / 'outside-link.json'
        try:
            link.symlink_to(outside)
        except OSError:
            return
        self.manifest({**self.module, 'schema': link.name})
        with self.assertRaisesRegex(ValueError, 'outside the schema directory'):
            _load_bundle(self.root)

    def test_rejects_duplicate_modules_fragment_paths_and_schema_rules(self):
        self.manifest(self.module, {**self.module, 'order': 20})
        with self.assertRaisesRegex(ValueError, 'Duplicate ID'):
            _load_bundle(self.root)
        self.manifest({**self.module, 'schema': ['site.json', 'site.json']})
        with self.assertRaisesRegex(ValueError, 'Duplicate schema fragment'):
            _load_bundle(self.root)
        self.write('site-copy.json', self.document)
        self.manifest({**self.module, 'schema': ['site.json', 'site-copy.json']})
        with self.assertRaisesRegex(ValueError, 'Duplicate schema property'):
            _load_bundle(self.root)
        self.write('other.json', {**self.document, 'id': 'other'})
        self.manifest(self.module, {**self.module, 'id': 'other', 'schema': 'other.json',
                                    'order': 20, 'matches': ['other']})
        with self.assertRaisesRegex(ValueError, 'Duplicate managed field schemas'):
            _load_bundle(self.root)

    def test_rejects_invalid_metadata_and_ui_without_a_schema(self):
        self.manifest({**self.module, 'category': 'undefined'})
        with self.assertRaisesRegex(ValueError, 'Invalid category'):
            _load_bundle(self.root)
        self.manifest(self.module)
        self.document['uiSchema']['fields']['unknown'] = {'label': 'Unknown', 'kind': 'text'}
        self.write('site.json', self.document)
        with self.assertRaisesRegex(ValueError, 'has no data declaration'):
            _load_bundle(self.root)
        (self.root / 'manifest.json').write_text('{"version":1,"version":1}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Duplicate JSON member'):
            _load_bundle(self.root)

    def plugin(self, *, name='fixture', include_manifest=True, order=20, matches=None):
        package = self.root.parent / name
        package.mkdir(exist_ok=True)
        identifier = f'sms.{name}'
        document = {'id': identifier, 'dataSchema': {'$schema': DRAFT7, 'type': 'object', 'properties': {
            'sms': {'type': 'object', 'properties': {name: {'type': 'object', 'properties': {
                'name': {'type': 'string'},
            }}}},
        }}, 'uiSchema': {'fields': {f'{identifier}.name': {'kind': 'text', 'label': 'Name'}}}}
        if include_manifest:
            document['manifest'] = {**self.module, 'id': identifier, 'topic': identifier, 'order': order,
                                    'labelKey': f'module.{identifier}',
                                    'matches': [identifier] if matches is None else matches}
            del document['manifest']['schema']
        (package / 'schema.json').write_text(json.dumps(document), encoding='utf-8')
        return SimpleNamespace(path=package, id=name, kind='sms')

    def test_plugin_modules_are_opt_in_and_keep_the_bundled_order(self):
        self.manifest(self.module)
        plugin = self.plugin(order=5)
        manifest, documents, _, _, locales, labels, rejected = _load_bundle(self.root, plugins=[plugin])
        self.assertEqual(list(documents), ['sms.fixture', 'site'])
        self.assertNotIn('manifest', documents['sms.fixture'])
        self.assertEqual(manifest['modules'][0]['schema'], 'plugins/sms/fixture/schema.json')
        self.assertEqual(locales, {'sms.fixture': plugin.path.resolve()})
        self.assertEqual(labels, {'module.sms.fixture': 'sms.fixture'})
        self.assertFalse(rejected)
        external = self.plugin(include_manifest=False)
        self.assertEqual(list(_load_bundle(self.root, plugins=[external])[1]), ['site'])

    def test_plugin_schema_cannot_take_over_another_section_or_duplicate_id(self):
        self.manifest(self.module)
        with self.assertRaisesRegex(ValueError, 'outside its configuration section'):
            _load_bundle(self.root, plugins=[self.plugin(matches=['app'])])
        plugin = self.plugin()
        with self.assertRaisesRegex(ValueError, 'Duplicate ID'):
            _load_bundle(self.root, plugins=[plugin, plugin])

    def test_plugins_may_share_an_order_and_sort_by_stable_id(self):
        self.manifest(self.module)
        plugins = [self.plugin(name='zeta', order=10), self.plugin(name='alpha', order=10)]
        bundle = _load_bundle(self.root, plugins=plugins)
        self.assertEqual(list(bundle.documents), ['site', 'sms.alpha', 'sms.zeta'])
        self.assertFalse(bundle.rejected)

    def test_legacy_plugin_still_checks_its_declared_fields_without_a_manifest(self):
        package = self.plugin(include_manifest=False)
        original = check_plugin_schema(package)
        path = package.path / 'schema.json'
        self.assertNotIn('manifest', original)
        self.assertEqual(check_plugin_schema(package), original)
        path.write_text('{"dataSchema":{"type":"object"}}', encoding='utf-8')
        self.assertEqual(check_plugin_schema(package), {'dataSchema': {'type': 'object'}})

    def test_plugin_ui_and_schema_must_agree(self):
        package = self.plugin()
        path = 'sms.fixture.name'
        for rule, metadata, reason in (
            ({'type': 'integer'}, {'kind': 'text'}, 'kind contradicts'),
            ({'type': 'array', 'items': {'type': 'integer'}}, {'kind': 'string_list'}, 'kind contradicts'),
            ({'type': 'string', 'enum': ['exact']}, {'kind': 'choice', 'choices': [['other', 'Other']]},
             'choices contradict'),
            ({'type': 'string'}, {'kind': 'text', 'secret': True}, 'flag contradicts'),
            ({'type': 'string', 'readOnly': True}, {'kind': 'text', 'read_only': False}, 'flag contradicts'),
            ({'type': 'string'}, {'kind': 'text', 'ui:widget': 'password'}, 'widget contradicts its schema'),
            ({'type': 'array', 'items': {'type': 'string'}},
             {'kind': 'string_list', 'ui:widget': 'checkboxes'}, 'widget contradicts its kind'),
            ({'type': 'array', 'uniqueItems': True, 'items': {'type': 'string', 'enum': ['yes']}},
             {'kind': 'choices', 'ui:widget': 'checkboxes', 'ui:options': {'searchable': True}}, 'widget options'),
            ({'type': 'string'}, {'kind': 'text', 'visibleWhen': {'path': 'sms.fixture.unknown', 'equals': True}},
             'visibility requires a declared field'),
        ):
            with self.subTest(metadata=metadata), self.assertRaisesRegex(ValueError, reason):
                document = check_plugin_schema(package)
                document['uiSchema']['fields'][path].update(metadata)
                document['dataSchema']['properties']['sms']['properties']['fixture']['properties']['name'] = rule
                validate_plugin_schema_document(document, section='sms.fixture')

    def test_invalid_installed_schema_does_not_block_other_modules_at_runtime(self):
        self.manifest(self.module)
        broken = self.plugin(name='broken', matches=['app.secret_key'])
        malformed = self.plugin(name='malformed')
        path = malformed.path / 'schema.json'
        document = json.loads(path.read_text(encoding='utf-8'))
        document['uiSchema']['fields']['sms.malformed.name']['kind'] = 'boolean'
        path.write_text(json.dumps(document), encoding='utf-8')
        valid = self.plugin()
        with self.assertLogs('utils.config.schema_manifest', level='WARNING') as messages:
            _, documents, _, matches, _, _, rejected = _load_bundle(
                self.root, plugins=[broken, malformed, valid], strict_plugins=False,
            )
        self.assertEqual(list(documents), ['site', 'sms.fixture'])
        self.assertEqual(set(matches), {'app', 'sms.fixture'})
        self.assertEqual(rejected, ('sms/broken', 'sms/malformed'))
        self.assertNotIn('secret_key', ' '.join(messages.output))
