import json
from dataclasses import replace
from pathlib import Path
from struct import unpack
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from django.conf import settings
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from deploy.teams.build_app import manifest, write_package
from utils.config import get_config
from utils.oauth import OAuthFactory


ORIGIN = 'https://pwd.example.invalid'
APP_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
BOT_ID = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
PACKAGE_INPUT = {
    'origin': ORIGIN, 'app_id': APP_ID, 'developer_name': 'Example IT',
    'privacy_url': 'https://example.invalid/privacy', 'terms_url': 'https://example.invalid/terms',
}


@override_settings(PUBLIC_ORIGIN=ORIGIN)
class TeamsEntryTests(SimpleTestCase):
    def setUp(self):
        self.config = get_config()
        self.enterContext(patch.dict(self.config.get_dict('auth'), {'providers': ['entra']}))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('Unexpected Teams connection')))
        self.url = reverse('teams_entry')

    def test_launcher_exposes_one_fixed_browser_link_and_scope_limited_framing(self):
        response = self.client.get(self.url, {'next': 'https://elsewhere.invalid/', 'state': 'ignored-state'})
        self.assertContains(response, f'{ORIGIN}/auth?provider=entra&amp;next=serviceCenter&amp;realm=default')
        self.assertContains(response, 'target="_blank" rel="noopener noreferrer"')
        self.assertContains(response, 'integrity="sha384-')
        self.assertNotContains(response, 'elsewhere.invalid')
        self.assertNotContains(response, 'ignored-state')
        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.assertNotIn('X-Frame-Options', response.headers)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(response['Referrer-Policy'], 'no-referrer')
        self.assertIn("frame-ancestors https://teams.microsoft.com", response['Content-Security-Policy'])
        self.assertIn("form-action 'none'", response['Content-Security-Policy'])
        self.assertEqual(self.client.get(reverse('login'))['X-Frame-Options'], 'DENY')
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_requires_https_and_an_eligible_realm(self):
        with override_settings(PUBLIC_ORIGIN='http://pwd.example.invalid'):
            self.assertEqual(self.client.get(self.url).status_code, 404)
        with patch.dict(self.config.get_dict('auth'), {'providers': ['wework']}):
            self.assertEqual(self.client.get(self.url).status_code, 404)
        with patch.dict(self.config._config, {'realms': {
            'east': {'providers': ['entra']}, 'west': {'providers': ['wework']},
        }}):
            for query in ('', '?realm=unknown', '?realm=west', '?realm=east&realm=west'):
                with self.subTest(query=query):
                    self.assertEqual(self.client.get(self.url + query).status_code, 404)
            response = self.client.get(self.url, {'realm': 'east'})
            self.assertContains(response, f'{ORIGIN}/auth?provider=entra&amp;next=serviceCenter&amp;realm=east')

    def test_localized_launcher(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'en'
        response = self.client.get(self.url)
        self.assertContains(response, '<html lang="en">')
        self.assertContains(response, 'Continue with Microsoft Entra ID.')
        self.assertContains(response, 'Open in browser')

    def test_non_bundled_adapter_with_the_same_id_does_not_serve_the_launcher(self):
        adapter = OAuthFactory.provider_class('entra')
        with TemporaryDirectory() as root:
            substitute = replace(adapter.__plugin__, path=Path(root) / 'authentication' / 'entra')
            with patch.object(adapter, '__plugin__', substitute):
                self.assertEqual(self.client.get(self.url).status_code, 404)


class TeamsPackageTests(SimpleTestCase):
    def test_builds_personal_app_with_valid_icons_and_optional_notification_bot(self):
        data = manifest(**PACKAGE_INPUT, realm='east', bot_id=BOT_ID)
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'sspp-teams.zip'
            write_package(path, data)
            with ZipFile(path) as package:
                self.assertIsNone(package.testzip())
                self.assertEqual(set(package.namelist()), {'manifest.json', 'color.png', 'outline.png'})
                info = json.loads(package.read('manifest.json'))
                for filename, dimension in (('color.png', 192), ('outline.png', 32)):
                    image = package.read(filename)
                    self.assertTrue(image.startswith(b'\x89PNG\r\n\x1a\n'))
                    self.assertEqual(unpack('>II', image[16:24]), (dimension, dimension))
            with self.assertRaises(FileExistsError):
                write_package(path, data)

        self.assertEqual(info['id'], APP_ID)
        self.assertEqual(info['validDomains'], ['pwd.example.invalid'])
        self.assertEqual(info['devicePermissions'], ['openExternal'])
        self.assertEqual(info['defaultInstallScope'], 'personal')
        self.assertEqual(info['bots'], [{'botId': BOT_ID, 'scopes': ['personal'], 'isNotificationOnly': True}])
        self.assertNotIn('webApplicationInfo', info)
        tab, = info['staticTabs']
        self.assertEqual(tab['scopes'], ['personal'])
        self.assertEqual(tab['contentUrl'], f'{ORIGIN}/integrations/teams/?realm=east')
        self.assertEqual(tab['websiteUrl'], f'{ORIGIN}/auth?provider=entra&next=serviceCenter&realm=east')

        default = manifest(**PACKAGE_INPUT, language='zh-hans')
        self.assertNotIn('bots', default)
        self.assertEqual(default['name']['short'], '账号自助服务')
        self.assertEqual(default['staticTabs'][0]['contentUrl'], f'{ORIGIN}/integrations/teams/')

    def test_rejects_non_https_or_invalid_manifest_inputs(self):
        for field, value in (
            ('origin', 'http://pwd.example.invalid'), ('origin', 'https://pwd.example.invalid/console/'),
            ('origin', 'https://user:password@pwd.example.invalid'),
            ('origin', 'https://pwd.example.invalid?next=https://elsewhere.invalid'),
            ('origin', 'https://pwd.example.invalid-'),
            ('realm', 'east&next=other'), ('app_id', 'not-a-guid'), ('bot_id', 'not-a-guid'),
            ('developer_name', 'a' * 33), ('version', '1'), ('privacy_url', 'http://example.invalid/privacy'),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                manifest(**{**PACKAGE_INPUT, field: value})
