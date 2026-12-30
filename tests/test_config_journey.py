import json
import secrets
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import pyotp
import yaml
from django.test import SimpleTestCase


REPO = Path(__file__).resolve().parents[1]
ORIGIN = "https://testserver"
SYSTEM_USER = "managed-config-lab-system"
YAML_NAME = "Configuration Journey YAML"
FIRST_NAME = "Configuration Journey Managed First"
SECOND_NAME = "Configuration Journey Managed Second"
BRAND_FIELD = "yaml_text"


def provision_system_user():
    import django

    django.setup()
    from django.contrib.auth import get_user_model
    from django.core.management import call_command

    get_user_model().objects.create_user(username=SYSTEM_USER, password=json.load(sys.stdin)["password"])
    call_command("console_roles", grant=SYSTEM_USER, role="system")


class ConsoleBrowser:
    def __init__(self, password, recovery_file):
        from django.test import Client
        from django.urls import reverse

        self.password = password
        self.recovery_file = Path(recovery_file)
        self.client = Client(enforce_csrf_checks=True)
        self.employee = Client(enforce_csrf_checks=True)
        self.login_url = reverse("console_login")
        self.home_url = reverse("console_home")
        self.activation_url = reverse("console_mfa_activate")
        self.challenge_url = reverse("console_mfa_challenge")
        self.settings_url = reverse("console_settings")
        self.employee_url = reverse("index")
        self.group = None

    def assert_employee_name(self, name):
        page = self.employee.get(self.employee_url, secure=True)
        assert page.status_code == 200, page.status_code
        assert f"<title>{name}</title>" in page.content.decode(), name

    def login(self, *, initialize_mfa=False):
        fields = {"username": SYSTEM_USER, "password": self.password}
        assert self.client.get(self.login_url, secure=True).status_code == 200
        denied = self.client.post(self.login_url, fields, secure=True, HTTP_ORIGIN=ORIGIN)
        assert denied.status_code == 403, denied.status_code
        accepted = self.post(self.login_url, fields)
        expected = self.activation_url if initialize_mfa else self.challenge_url
        assert accepted.status_code == 302 and accepted.url == expected, (accepted.status_code, accepted.get("Location"))
        assert self.client.get(self.home_url, secure=True).status_code == 302
        if initialize_mfa:
            self.initialize_mfa()
        else:
            codes = json.loads(self.recovery_file.read_text(encoding="utf-8"))
            accepted = self.post(self.challenge_url, {"code": codes[0]})
            assert accepted.status_code == 302 and accepted.url == self.home_url, accepted.status_code
            self.recovery_file.write_text(json.dumps(codes[1:]), encoding="utf-8")
        assert self.client.get(self.home_url, secure=True).status_code == 200

    def initialize_mfa(self):
        from django.contrib.auth import get_user_model

        from apps.control.mfa import issue_console_activation

        user = get_user_model().objects.get(username=SYSTEM_USER)
        activation = issue_console_activation(user)
        # Reissuing an activation invalidates any earlier password-only challenge.
        fields = {"username": SYSTEM_USER, "password": self.password}
        accepted = self.post(self.login_url, fields)
        assert accepted.status_code == 302 and accepted.url == self.activation_url, accepted.status_code
        started = self.post(self.activation_url, {"action": "start", "activation_code": activation})
        assert started.status_code == 200, started.status_code
        secret = started.context["provisioning"]["secret"]
        result = self.post(self.activation_url, {"action": "confirm", "code": pyotp.TOTP(secret).now()})
        assert result.status_code == 200, result.status_code
        codes = result.context["recovery_codes"]
        assert len(codes) == 10
        self.recovery_file.write_text(json.dumps(codes), encoding="utf-8")

    def editor(self):
        field = f'name="{BRAND_FIELD}"'.encode()
        query = {"group": self.group or "appearance"}
        page = self.client.get(self.settings_url, query, secure=True)
        assert page.status_code == 200, page.status_code
        if self.group is None and field not in page.content:
            for group in page.context["groups"]:
                candidate = self.client.get(self.settings_url, {"group": group["id"]}, secure=True)
                assert candidate.status_code == 200, candidate.status_code
                if field in candidate.content:
                    page = candidate
                    break
        assert field in page.content
        self.group = page.context["group"]
        return page.context

    def post(self, url, fields):
        from django.conf import settings

        token = self.client.cookies[settings.CSRF_COOKIE_NAME].value
        return self.client.post(url, fields, secure=True, HTTP_ORIGIN=ORIGIN, HTTP_X_CSRFTOKEN=token)

    def submit(self, action, state, **extra):
        fields = {
            "action": action, "group": self.group,
            "expected_version": state["expected_version"], "draft_revision": state["draft_revision"] or "",
            **extra,
        }
        return self.post(self.settings_url, fields)

    def publish_name(self, state, name):
        values = {BRAND_FIELD: yaml.safe_dump({"branding": {"name": name}}), "mode": "yaml"}
        preview = self.submit("preview", state, **values)
        assert preview.status_code == 200 and name.encode() in preview.content, preview.status_code
        assert preview.context["diff_is_preview"] and preview.context["diff"]
        unchanged = self.editor()
        assert unchanged["draft_revision"] == state["draft_revision"]
        assert unchanged["expected_version"] == state["expected_version"]

        saved = self.submit("save", unchanged, **values)
        assert saved.status_code == 302, saved.status_code
        draft = self.editor()
        assert draft["draft_revision"] and draft["draft_revision"] != state["draft_revision"]

        denied = self.submit("publish", draft, password="wrong-lab-password")
        assert denied.status_code == 401, denied.status_code
        assert self.editor()["expected_version"] == state["expected_version"]

        published = self.submit("publish", draft, password=self.password)
        assert published.status_code == 302, published.status_code


def run_console_phase():
    from django.test.utils import setup_test_environment
    from utils.ldap.factory import LDAPFactory

    command = json.load(sys.stdin)
    directory = MagicMock()
    directory.login_user = "managed-config-lab-service"
    directory.ldap_type = "ad"
    directory.get_service_account_groups.return_value = (True, [])
    with patch.object(LDAPFactory, "create_adapter", return_value=directory):
        from config.wsgi import application

        assert callable(application)
        setup_test_environment()
        browser = ConsoleBrowser(command["password"], command["recovery_file"])
        browser.assert_employee_name(command["running_name"])
        action = command["action"]
        if action == "observe":
            return

        browser.login(initialize_mfa=command.get("initialize_mfa", False))
        before = browser.editor()
        running = before["running_version"] or 0
        assert running == command["running_version"], running
        assert not before["restart_pending"]

        if action == "publish":
            browser.publish_name(before, command["new_name"])
        elif action == "rollback":
            response = browser.submit("rollback", before, version=command["target_version"], password=browser.password)
            assert response.status_code == 302, response.status_code
        elif action == "yaml":
            response = browser.submit("yaml", before, password=browser.password)
            assert response.status_code == 302, response.status_code
        else:
            raise ValueError(f"Unexpected config journey action: {action}")

        browser.assert_employee_name(command["running_name"])
        after = browser.editor()
        assert (after["running_version"] or 0) == running
        assert after["restart_pending"] is True
        print(json.dumps({"published_version": after["published_version"]}))


class ManagedConfigJourneyTests(SimpleTestCase):
    def test_control_console_publish_restart_rollback_and_restore_yaml(self):
        with TemporaryDirectory(prefix="sspp-config-journey-") as directory:
            root = Path(directory)
            config_file = root / "app.yaml"
            data = yaml.safe_load((REPO / "conf/config.yaml.example").read_text(encoding="utf-8"))
            data["app"].update(secret_key=secrets.token_urlsafe(48), debug=False)
            data["branding"] = {"name": YAML_NAME}
            data["oauth"]["home_url"] = ORIGIN
            data["auth"].update(provider="", providers=[])
            data["ldap"].update(
                host="directory.example.invalid", domain="example.invalid", base_dn="dc=example,dc=invalid",
                login_user="managed-config-lab-service", login_password=secrets.token_urlsafe(24),
            )
            data["control"].update(enabled=True, database={"engine": "sqlite", "name": str(root / "control.sqlite3")})
            data["cache"]["backend"] = "memory"
            data["sms"]["enabled"] = False
            yaml_contents = yaml.safe_dump(data, sort_keys=False).encode()
            config_file.write_bytes(yaml_contents)
            env = {
                "APP_CONFIG_FILE": str(config_file), "APP_ENV": "prod", "DJANGO_SETTINGS_MODULE": "config.settings",
                "SSPP_MANAGED_CONFIG": "1", "LOG_PATH": str(root), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
            }
            password = "Synthetic-Console-" + secrets.token_urlsafe(32)
            self.worker(env, "manage.py", "migrate", "--noinput")
            self.worker(env, "-c", "from tests.test_config_journey import provision_system_user\nprovision_system_user()",
                        payload={"password": password})

            first = self.phase(env, password, "publish", YAML_NAME, 0, new_name=FIRST_NAME, initialize_mfa=True)
            self.assertGreater(first, 0)
            second = self.phase(env, password, "publish", FIRST_NAME, first, new_name=SECOND_NAME)
            self.assertGreater(second, first)
            self.phase({**env, "SSPP_MANAGED_CONFIG": "0"}, password, "observe", YAML_NAME, 0)
            rollback = self.phase(env, password, "rollback", SECOND_NAME, second, target_version=first)
            self.assertGreater(rollback, second)
            self.phase(env, password, "yaml", FIRST_NAME, rollback)
            self.phase(env, password, "observe", YAML_NAME, 0)

            self.assertEqual(config_file.read_bytes(), yaml_contents)

    def phase(self, env, password, action, name, running_version, **fields):
        recovery_file = Path(env["APP_CONFIG_FILE"]).with_name("authenticator-recovery.json")
        output = self.worker(
            env, "-c", "from tests.test_config_journey import run_console_phase\nrun_console_phase()",
            payload={"password": password, "action": action, "running_name": name,
                     "running_version": running_version, "recovery_file": str(recovery_file), **fields},
        )
        if action != "observe":
            return json.loads(output.splitlines()[-1])["published_version"]

    def worker(self, env, *args, payload=None):
        result = subprocess.run(
            [sys.executable, "-B", *args], cwd=REPO, env=env,
            input=json.dumps(payload) if payload is not None else None,
            capture_output=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, f"{result.stdout}\n{result.stderr}")
        return result.stdout
