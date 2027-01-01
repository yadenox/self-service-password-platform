"""Exercise the copied third-party SMS plugin in a fresh application process."""

import os
import re
import sys
import unittest
from importlib import import_module
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urljoin

import yaml

from tests.lab.demo import _block_outbound
from tests.offline import install_network_guard


PROVIDER = 'cedar-relay'
SECTION = f'sms.{PROVIDER}'
TOKEN = 'SSPP_SMS_CEDAR_RELAY_ACCESS_TOKEN'
SETTINGS_URL = '/console/settings/?mode=form'
INVENTORY_URL = '/console/integrations/plugins/'


def console():
    import pyotp
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from django.test import Client

    from apps.control.mfa import _cipher
    from apps.control.mfa_models import ConsoleMFA
    from apps.control.permissions import bootstrap_roles, grant_role

    call_command('migrate', verbosity=0, interactive=False)
    bootstrap_roles()
    user, _ = get_user_model().objects.get_or_create(username='dropin-admin')
    user.set_password('Fixture!Console27')
    user.save()
    grant_role(user, 'system')
    seed = pyotp.random_base32()
    state, _ = ConsoleMFA.objects.get_or_create(user=user)
    state.encrypted_secret = _cipher(state).encrypt(seed.encode('ascii')).decode('ascii')
    state.last_time_step = -1
    state.save()

    client = Client(enforce_csrf_checks=True)
    client.get('/console/login/')
    login = post(client, '/console/login/', {'username': user.username, 'password': 'Fixture!Console27'})
    assert login.url == '/console/mfa/challenge/'
    client.get(login.url)
    result = post(client, login.url, {'code': pyotp.TOTP(seed).now()})
    assert result.url == '/console/'
    return client


def post(client, url, data, *, json=False):
    options = {'content_type': 'application/json'} if json else {}
    return client.post(url, data, HTTP_X_CSRFTOKEN=client.cookies['csrftoken'].value, **options)


def document(client, language='en'):
    response = client.get(SETTINGS_URL + '&document=1', HTTP_ACCEPT_LANGUAGE=language)
    assert response.status_code == 200, ('schema document', response.status_code)
    assert os.environ[TOKEN].encode() not in response.content, 'Form data exposed the resolved credential'
    return response.json()


def inventory_contains_provider(client):
    url = INVENTORY_URL
    marker = f'data-plugin-id="{PROVIDER}"'.encode()
    while url:
        response = client.get(url, HTTP_ACCEPT_LANGUAGE='en')
        assert response.status_code == 200, ('plugin inventory', response.status_code)
        if marker in response.content:
            return True
        next_url = response.context['page'].next_url
        url = urljoin(url, next_url) if next_url else ''
    return False


def assert_present(client, *, active=False):
    from utils import plugins
    from utils.config.sms_provider_contracts import sms_provider_extension, sms_setup_references
    from utils.sms import SMSFactory

    assert not plugins.issues('sms')
    assert {'twilio', 'bird', PROVIDER} <= set(SMSFactory.list_providers())
    assert SMSFactory.get_provider_info(PROVIDER)['registered']
    extension = sms_provider_extension(PROVIDER)
    assert sms_setup_references(PROVIDER, extension)['access_token'] == (TOKEN, False)
    assert inventory_contains_provider(client)
    html = client.get(SETTINGS_URL)
    assert html.status_code == 200 and b'data-config-form' in html.content
    route_path, credential_path = f'{SECTION}.route', f'{SECTION}.access_token'
    for language, module_label, route_label, credential_label, primary, standby in (
        ('en', 'Cedar Relay', 'Relay route', 'Relay access token', 'Primary', 'Standby'),
        ('zh-hans', '雪松中继', '中继线路', '中继访问令牌', '主线路', '备用线路'),
    ):
        payload = document(client, language)
        fields = payload['uiSchema']['fields']
        group = next(group for group in payload['uiSchema']['groups'] if group['id'] == SECTION)
        assert group['label'] == module_label and group['category'] == 'sms'
        assert set(group['fields']) == {route_path, credential_path}
        assert [PROVIDER, module_label] in fields['sms.provider']['choices']
        route, credential = fields[route_path], fields[credential_path]
        assert route['label'] == route_label and credential['label'] == credential_label
        assert route['choices'] == [['primary', primary], ['standby', standby]], (language, route['choices'])
        assert credential['ui:widget'] == 'password'
        visibility = {'path': 'sms.provider', 'equals': PROVIDER}
        assert route['visibleWhen'] == credential['visibleWhen'] == visibility
        assert payload['dataSchema']['properties'][route_path]['enum'] == ['primary', 'standby']
        assert payload['dataSchema']['properties'][credential_path]['writeOnly'] is True
        assert credential_path not in payload['data']
        assert bool(payload['sources'][credential_path]['configured']) is active


def assert_absent(client):
    from utils import plugins
    from utils.sms import SMSFactory

    assert PROVIDER not in {plugin.id for plugin in plugins.discover('sms')}
    assert {'twilio', 'bird'} <= set(SMSFactory.list_providers())
    assert not SMSFactory.get_provider_info(PROVIDER)['registered']
    assert not inventory_contains_provider(client)
    payload = document(client)
    assert PROVIDER not in {key for key, _ in payload['uiSchema']['fields']['sms.provider']['choices']}
    assert all(group['id'] != SECTION for group in payload['uiSchema']['groups'])
    for path in (f'{SECTION}.route', f'{SECTION}.access_token'):
        assert path not in payload['dataSchema']['properties'] and path not in payload['sources']


def submit(client, action, changes, *, proof=None, remove=()):
    data = {'action': action, 'revision': document(client)['revision'], 'changes': changes, 'remove': list(remove)}
    if proof is not None:
        data['proof'] = proof
    return post(client, SETTINGS_URL, data, json=True)


def apply(client, path, changes, *, remove=()):
    before = path.read_bytes()
    preview = submit(client, 'preview', changes, remove=remove)
    assert preview.status_code == 200, ('preview', preview.status_code, preview.json().get('code'), preview.json().get('errors'))
    assert os.environ[TOKEN].encode() not in preview.content, 'Preview exposed the resolved credential'
    assert path.read_bytes() == before
    evidence = preview.json()
    applied = submit(client, 'apply', changes, remove=remove, proof=evidence['proof'])
    assert applied.status_code == 200, ('apply', applied.status_code, applied.json().get('code'))
    assert os.environ[TOKEN].encode() not in applied.content, 'Apply exposed the resolved credential'
    assert applied.json()['job']
    return evidence['diff']


def configure(client, path):
    example = Path(__file__).resolve().parents[2] / 'plugins' / 'sms' / PROVIDER / 'config.yaml.example'
    sample = yaml.safe_load(example.read_text(encoding='utf-8'))
    sms, recovery = sample['sms'], sample['recovery']
    choices = {
        'sms.enabled': sms['enabled'], 'sms.provider': sms['provider'], f'{SECTION}.route': sms[PROVIDER]['route'],
        'recovery.unlock': recovery['unlock'], 'recovery.directory.sms_attribute': recovery['directory']['sms_attribute'],
    }
    missing = submit(client, 'preview', choices)
    assert missing.status_code == 400
    assert missing.json()['errors'] == [{'path': f'{SECTION}.access_token', 'code': 'required'}]
    reference = sms[PROVIDER]['access_token']
    assert reference == '${' + TOKEN + '}'
    diff = apply(client, path, {**choices, f'{SECTION}.access_token': reference})
    by_path = {entry['path']: entry for entry in diff}
    assert by_path['sms.provider']['after'] == PROVIDER
    token = by_path[f'{SECTION}.access_token']
    assert token['secret'] is True and token['after'] is True
    assert reference.encode() in path.read_bytes()
    assert b'# Independent deployment fixture.' in path.read_bytes()


def recover():
    from django.test import Client

    from utils.ldap.factory import LDAPFactory
    from utils.sms import SMSFactory

    from tests.lab import demo

    browser = Client(enforce_csrf_checks=True)
    provider = SMSFactory.get_current_provider(capability='recovery')
    assert provider.provider_type == PROVIDER
    directory = demo.DemoDirectory(demo.EMPLOYEE_REALM)
    login = {'username': 'jamie.lee', 'password': demo.EMPLOYEE_PASSWORD}
    with patch.object(LDAPFactory, 'create_adapter', new=staticmethod(lambda *_a, **_kw: directory)):
        browser.get('/login')
        assert post(browser, '/login', login).status_code == 401
        assert browser.get('/recover?operation=unlock').status_code == 200
        started = post(browser, '/recover?operation=unlock', {'username': login['username']})
        assert started.url == '/verify'
        delivery, = provider.deliveries
        assert delivery['recipient'] == '+12025550123' and delivery['route'] == 'primary'
        code = re.search(r'\b[0-9]{6}\b', delivery['text'])[0]
        challenge = browser.get(started.url)
        verified = post(browser, '/verify', {'step': challenge.context['step'], 'response': code})
        assert verified.url == '/unlockAccount'
        unlocked = browser.get(verified.url)
        result = post(browser, '/api/account/unlock', {key: unlocked.context[key] for key in ('username', 'code')})
        assert result.json()['success']
        assert post(browser, '/login', login).status_code == 302


def check_bundled_tests():
    from utils.sms import SMSFactory

    provider_module = SMSFactory.get_provider_info(PROVIDER)['module']
    package = provider_module.rsplit('.', 1)[0]
    provider_contract = import_module(f'{package}.tests.provider_contract')
    suite = unittest.defaultTestLoader.loadTestsFromModule(provider_contract)
    result = unittest.TextTestRunner(stream=sys.stdout).run(suite)
    assert result.wasSuccessful() and result.testsRun > 0


def main(phase, path):
    try:
        sys.audit('socket.getaddrinfo', 'offline-guard.invalid', None, 0, 0, 0)
    except PermissionError:
        pass
    else:
        install_network_guard()
    sys.addaudithook(_block_outbound)

    from config.wsgi import application
    from django.test.utils import setup_test_environment
    from apps.control import file_config
    from tests.lab.schema_form_server import BrowserFileAgent

    assert application is not None
    setup_test_environment()
    agent = BrowserFileAgent(path)
    try:
        with patch.object(file_config, 'exchange', new=agent.exchange):
            client = console()
            if phase in ('baseline', 'removed'):
                assert_absent(client)
            elif phase == 'install':
                assert_present(client)
                configure(client, path)
            elif phase == 'active':
                assert_present(client, active=True)
                before = path.read_bytes()
                switched = submit(client, 'preview', {f'{SECTION}.route': 'standby'})
                assert switched.status_code == 400 and 'proof' not in switched.json()
                assert path.read_bytes() == before
                check_bundled_tests()
                recover()
                apply(client, path, {'sms.enabled': False, 'sms.provider': 'twilio', 'recovery.unlock': []},
                      remove=(f'{SECTION}.route', f'{SECTION}.access_token'))
            elif phase == 'disabled':
                assert_present(client)
                assert not document(client)['data']['sms.enabled']
                assert document(client)['data']['sms.provider'] == 'twilio'
            else:
                raise ValueError('Unknown fixture phase')
    finally:
        agent.stop()
    if phase in ('install', 'active'):
        assert agent.job['state'] == 'succeeded'
    print(f'{phase}: OK')


if __name__ == '__main__':
    main(sys.argv[1], Path(sys.argv[2]))
