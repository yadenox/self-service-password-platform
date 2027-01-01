import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Thread
from time import time

import pyotp
import requests

from tests.lab.demo import TEST_MOBILE, TEST_RESET_MOBILE


class LocalDemoTests(unittest.TestCase):
    def setUp(self):
        self.lines = Queue()
        with TemporaryDirectory() as directory:
            unrelated_config = Path(directory) / 'config.yaml'
            unrelated_config.write_text('this is not a usable configuration', encoding='utf-8')
            environment = dict(os.environ, APP_CONFIG_FILE=str(unrelated_config), BIND_HOST='0.0.0.0')
            self.server = subprocess.Popen(
                [sys.executable, '-B', '-u', '-m', 'tests.lab.demo', '--port', '0', '--test-sms'],
                cwd=Path(__file__).resolve().parents[1], env=environment,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding='utf-8',
            )
            self.addCleanup(self.stop_demo)
            self.reader = Thread(target=self.read_output, daemon=True)
            self.reader.start()
            self.ready = self.read_event('ready')
            self.assertRegex(self.ready['origin'], r'^http://127\.0\.0\.1:[0-9]+$')

    def stop_demo(self):
        if self.server.poll() is None:
            self.server.terminate()
            try:
                self.server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.server.kill()
                self.server.wait(timeout=10)
        self.reader.join(timeout=10)
        self.server.stdout.close()

    def read_output(self):
        for line in self.server.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def read_event(self, expected):
        while True:
            try:
                line = self.lines.get(timeout=20)
            except Empty:
                self.fail(f'Timed out waiting for the demo {expected} event')
            if line is None:
                self.fail(f'The demo exited before the {expected} event ({self.server.poll()})')
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            self.assertEqual(data.get('event'), expected)
            return data

    def new_browser(self, language='en'):
        browser = requests.Session()
        browser.trust_env = False
        browser.headers['Accept-Language'] = language
        self.addCleanup(browser.close)
        return browser

    def get(self, browser, path, status=200):
        response = browser.get(self.ready['origin'] + path, allow_redirects=False, timeout=5)
        self.assertEqual(response.status_code, status, f'GET {path}')
        return response

    def post(self, browser, path, data, status=302):
        response = browser.post(self.ready['origin'] + path, data=data, allow_redirects=False,
                                headers={'X-CSRFToken': browser.cookies['csrftoken']}, timeout=5)
        self.assertEqual(response.status_code, status, f'POST {path}')
        return response

    def hidden_value(self, page, name):
        match = re.search(rf'name="{re.escape(name)}" value="([^"]+)"', page.text)
        self.assertIsNotNone(match, f'Missing {name} field at {page.url}')
        return match[1]

    def employee_login(self, browser, employee, *, password=None, status=302):
        self.get(browser, f'/login?realm={employee["realm"]}')
        login = {field: employee[field] for field in ('username', 'realm', 'password')}
        if password is not None:
            login['password'] = password
        return self.post(browser, '/login', login, status)

    def recover(self, browser, employee, operation, *, method='email'):
        group = {'email': 0, 'backup': 1, 'sms': 3}[method]
        path = f'/recover?operation={operation}'
        self.get(browser, f'{path}&realm={employee["realm"]}')
        started = self.post(browser, path, {'realm': employee['realm'], 'username': employee['username'], 'group': group})
        self.assertEqual(started.headers['Location'], '/verify')
        stage = self.get(browser, '/verify')
        if method == 'backup':
            code = employee['recoveryCode']
        else:
            if method == 'email':
                event, recipient = 'recovery_code', employee['email']
            else:
                event = 'sms_recovery_code'
                recipient = TEST_RESET_MOBILE if operation == 'reset' else TEST_MOBILE
            message = self.read_event(event)
            self.assertEqual(message['recipient'], recipient)
            code = message['code']
            self.assertTrue(re.fullmatch(r'[0-9]{6}', code), f'{method} generated an invalid code')
            wrong = f'{(int(code) + 1) % 1_000_000:06d}'
            stage = self.post(browser, '/verify', {'step': self.hidden_value(stage, 'step'), 'response': wrong},
                              status=200)
        proof = {'step': self.hidden_value(stage, 'step'), 'response': code}
        verified = self.post(browser, '/verify', proof)
        destination = '/resetPassword' if operation == 'reset' else '/unlockAccount'
        self.assertEqual(verified.headers['Location'], destination)
        self.post(browser, '/verify', proof, status=200)
        form = self.get(browser, destination)
        return {field: self.hidden_value(form, field) for field in ('username', 'code')}

    def begin_console_sign_in(self, browser):
        self.get(browser, '/console/login/')
        login = self.post(browser, '/console/login/', {k: self.ready['admin'][k] for k in ('username', 'password')})
        self.assertEqual(login.headers['Location'], '/console/mfa/challenge/')
        self.get(browser, login.headers['Location'])
        blocked = self.get(browser, '/console/', status=302)
        self.assertEqual(blocked.headers['Location'], '/console/login/')

    def sign_in_with_totp(self):
        admin = self.new_browser()
        self.begin_console_sign_in(admin)
        totp = pyotp.TOTP(self.ready['admin']['otpSecret'])
        step = int(time()) // totp.interval
        nearby = {totp.generate_otp(step + offset) for offset in range(-2, 3)}
        wrong = next(f'{value:06d}' for value in range(len(nearby) + 1) if f'{value:06d}' not in nearby)
        self.post(admin, '/console/mfa/challenge/', {'code': wrong}, status=401)
        self.get(admin, '/console/', status=302)
        step = int(time()) // totp.interval
        code = totp.generate_otp(step)
        checked = self.post(admin, '/console/mfa/challenge/', {'code': code})
        self.assertEqual(checked.headers['Location'], '/console/')

        replay = self.new_browser()
        self.begin_console_sign_in(replay)
        self.post(replay, '/console/mfa/challenge/', {'code': code}, status=401)
        self.assertLessEqual(abs(int(time()) // totp.interval - step), 1, 'The replay must occur within the TOTP window')
        self.get(replay, '/console/', status=302)
        return admin

    def test_reset_password_by_simulated_sms(self):
        employee = self.ready['employee']
        browser = self.new_browser()
        recovery = self.recover(browser, employee, 'reset', method='sms')
        password = 'Demo!SMSReset41'
        reset = self.post(browser, '/api/password/reset', {
            **recovery, 'new_password': password, 'confirm_password': password,
        }, status=200).json()
        self.assertTrue(reset['success'], reset.get('error_code'))
        self.assertTrue(reset['data']['authorization_consumed'])
        self.employee_login(browser, employee, status=401)
        login = self.employee_login(browser, employee, password=password)
        self.assertEqual(login.headers['Location'], '/serviceCenter')

    def test_employee_recovery_and_console_workflows(self):
        employee = self.ready['employee']
        alex = self.new_browser()
        login = self.employee_login(alex, employee)
        home = self.get(alex, login.headers['Location'])
        self.assertIn('lang="en"', home.text)
        self.assertIn('/console/employee/', home.text)

        nonlocal_host = alex.get(self.ready['origin'] + '/login', headers={'Host': 'outside.example.invalid'}, timeout=5)
        self.assertEqual(nonlocal_host.status_code, 400)
        password_fields = {'new_password': 'Demo!Changed29', 'confirm_password': 'Demo!Changed29'}
        changed = self.post(alex, '/api/password/change', {
            'username': employee['username'], 'realm': employee['realm'], 'old_password': employee['password'],
            **password_fields,
        }, status=200)
        self.assertTrue(changed.json()['success'], changed.json().get('error_code'))
        self.employee_login(alex, employee, status=401)
        self.employee_login(alex, employee, password=password_fields['new_password'])

        reset = self.recover(alex, employee, 'reset')
        reset_password = {'new_password': 'Demo!Reset37', 'confirm_password': 'Demo!Reset37'}
        result = self.post(alex, '/api/password/reset', {**reset, **reset_password}, status=200)
        self.assertTrue(result.json()['success'], result.json().get('error_code'))
        self.assertTrue(result.json()['data']['authorization_consumed'])
        self.employee_login(alex, employee, password=password_fields['new_password'], status=401)
        self.employee_login(alex, employee, password=reset_password['new_password'])

        jamie = self.new_browser()
        locked = self.ready['lockedEmployee']
        self.employee_login(jamie, locked, status=401)
        unlock = self.recover(jamie, locked, 'unlock', method='sms')
        result = self.post(jamie, '/api/account/unlock', unlock, status=200)
        self.assertTrue(result.json()['success'], result.json().get('error_code'))
        self.employee_login(jamie, locked)

        admin = self.sign_in_with_totp()
        dashboard = self.get(admin, '/console/')
        self.assertIn('Headquarters', dashboard.text)
        self.assertIn('Research', dashboard.text)
        settings = self.get(admin, '/console/settings/?group=research.ldap')
        self.assertIn('dc.rd.example.invalid', settings.text)
        self.post(admin, '/console/realm/', {'realm': self.ready['approvalRealm']})

        approvable = self.ready['approvalEmployee']
        taylor = self.new_browser()
        self.employee_login(taylor, approvable, status=401)
        unlock = self.recover(taylor, approvable, 'unlock', method='backup')
        query = '/api/approvals?operation=unlock'
        pending = self.get(taylor, query).json()['data']['approval']
        self.assertEqual(pending['status'], 'pending')
        gated = self.post(taylor, '/api/account/unlock', unlock, status=200).json()
        self.assertEqual(gated['error_code'], 'APPROVAL_REQUIRED')
        approvals = self.get(admin, '/console/approvals/')
        self.assertIn(approvable['username'], approvals.text)
        decision = f'/console/approvals/{pending["id"]}/approve/'
        self.assertIn(decision, approvals.text)
        self.post(admin, decision, {})
        approved = self.get(taylor, query).json()['data']['approval']
        self.assertEqual(approved['status'], 'approved')
        completed = self.post(taylor, '/api/account/unlock', {**unlock, 'approval_id': approved['id']}, status=200)
        self.assertTrue(completed.json()['success'], completed.json().get('error_code'))
        self.employee_login(taylor, approvable)
