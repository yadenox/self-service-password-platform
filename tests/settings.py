from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from utils.config import init_config
from utils.config.django_defaults import *
from utils.config.django_runtime import build_runtime_settings


SECRET_KEY = "offline-tests-secret-key-for-django"
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"null": {"class": "logging.NullHandler"}},
    "root": {"handlers": ["null"]},
}

sample = Path(BASE_DIR) / "conf" / "config.yaml.example"
with sample.open(encoding="utf-8") as sample_file:
    data = yaml.safe_load(sample_file)

data["app"].update(secret_key=SECRET_KEY, allowed_hosts=["testserver", "localhost"])
data["auth"].pop("providers", None)
data["auth"]["provider"] = "wework"
data["oauth"]["home_url"] = "http://testserver"
data["oauth_providers"]["wework"].update(
    corp_id="offline-corp", agent_id="offline-agent", agent_secret="offline-agent-secret"
)
data["ldap"].update(
    host="directory.invalid", domain="example.invalid", base_dn="dc=example,dc=invalid",
    login_user="offline-service", login_password="offline-service-password",
)
data["ldap"]["security"].update(validate_permissions_on_startup=False, validation_mode="disabled")
data["cache"].update(backend="memory")
data["cache"]["memory"]["location"] = "offline-tests"
data["sms"].update(enabled=False)

with TemporaryDirectory(prefix="password-platform-tests-") as directory:
    fixture = Path(directory) / "config.yaml"
    fixture.write_text(yaml.safe_dump(data), encoding="utf-8")
    config = init_config(fixture, {})
    globals().update(build_runtime_settings(config, {"APP_ENV": "dev"}))

DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
# Existing business tests use the legacy sign-in fixture. MFA tests enable it.
CONSOLE_MFA_REQUIRED = False
