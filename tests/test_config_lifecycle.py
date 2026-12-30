import json
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from apps.control import config_store
from apps.control.audit_models import AuditEvent
from apps.control.config_lifecycle import history_compatibility, preview_retirement
from apps.control.config_models import ManagedConfigDraft, ManagedConfigVersion
from apps.control.permissions import bootstrap_roles, grant_role
from utils.config import extensions
from utils.config.config_manager import ConfigurationError
from utils.config.managed import ManagedField
from utils.config.managed_runtime import get_yaml_baseline


@override_settings(CONTROL_ENABLED=True, SSPP_MANAGED_CONFIG=True)
class ManagedLifecycleTests(TestCase):
    module = "lifecycle_fixture"
    endpoint = f"extensions.{module}.endpoint"
    new_endpoint = f"extensions.{module}.new_endpoint"
    credential = f"extensions.{module}.token"
    caption = f"extensions.{module}.caption"
    new_caption = f"extensions.{module}.new_caption"
    count = f"extensions.{module}.count"
    unrelated = {"app.title": "Other managed setting"}

    def setUp(self):
        baseline = get_yaml_baseline()
        self.baseline = baseline
        baseline._config["control"]["enabled"] = True
        baseline._config["control"]["database"] = {"engine": "sqlite", "name": "lifecycle-fixture.sqlite3"}
        self.enterContext(patch("utils.config.managed_runtime.get_yaml_baseline", return_value=baseline))
        self.enterContext(patch.dict("os.environ", {"APP_ENV": "dev"}, clear=True))
        self.extension = extensions.ConfigExtension(
            "Lifecycle fixture",
            fields=(ManagedField("endpoint", "Endpoint"), ManagedField("new_endpoint", "New endpoint"),
                    ManagedField("token", "Credential", secret=True),
                    ManagedField("caption", "Caption"), ManagedField("new_caption", "New caption"),
                    ManagedField("count", "Count", kind="integer")),
            credential_targets=("endpoint",),
        )
        self.install = self.enterContext(patch.object(extensions, "module_extensions"))
        self.install.return_value = ((self.module, self.extension),)
        bootstrap_roles()
        self.actor = get_user_model().objects.create_user(username="lifecycle-operator")
        grant_role(self.actor, "system")

    def run_json(self, command, *args, **options):
        output = StringIO()
        call_command(command, *args, stdout=output, json=True, **options)
        return json.loads(output.getvalue())

    def publish(self, overrides):
        version = config_store.get_published_version()
        draft = config_store.save_draft(self.actor, overrides, expected_version=version)["draft"]
        return config_store.publish(self.actor, expected_version=version, draft_token=draft["token"])

    def test_missing_extension_fails_active_preflight_without_emitting_values(self):
        version = self.publish({self.endpoint: "local.invalid", self.credential: "fixture-hidden-value"})
        self.install.return_value = ()
        output = StringIO()
        with self.assertRaises(CommandError):
            call_command("managed_config_preflight", stdout=output, json=True, expected_version=version)
        self.assertNotIn("fixture-hidden-value", output.getvalue())
        report = json.loads(output.getvalue())
        self.assertFalse(report["ok"])
        self.assertEqual(report["published_version"], version)
        self.assertTrue(any(item["status"] == "error" and item.get("path") == self.credential
                            for item in report["checks"]))

    def test_retirement_only_removes_module_values_and_retains_history_and_draft(self):
        initial = self.publish({**self.unrelated, self.endpoint: "local.invalid", self.credential: "fixture-hidden-value"})
        config_store.save_draft(self.actor, {"app.title": "Other draft setting"}, expected_version=initial)
        plan = self.run_json("managed_config_retire", self.module, expected_version=initial)
        self.assertEqual(preview_retirement(self.actor, self.module, expected_version=initial), plan)
        nonadmin = get_user_model().objects.create_user(username="lifecycle-unprivileged")
        with self.assertRaises(config_store.ConfigStoreAccessError):
            preview_retirement(nonadmin, self.module, expected_version=initial)
        self.assertEqual(plan["affected_paths"], [self.endpoint, self.credential])
        self.assertEqual(plan["affected_drafts"], 1)
        self.assertEqual(plan["affected_versions"], [initial])
        self.assertFalse(plan["ready_to_remove"])
        self.assertEqual(ManagedConfigVersion.objects.count(), 1)
        self.assertFalse(AuditEvent.objects.filter(data__operation="managed_config_retire").exists())

        with patch("utils.config.managed.validate_overrides", side_effect=ConfigurationError(
            "app.title", "synthetic-sensitive-error",
        )):
            blocked = self.run_json("managed_config_retire", self.module, expected_version=initial)
            self.assertEqual(blocked["affected_paths"], plan["affected_paths"])
            self.assertEqual(blocked["blocking_checks"][0]["path"], "app.title")
            self.assertNotIn("synthetic-sensitive-error", json.dumps(blocked))
            with self.assertRaises(CommandError):
                call_command("managed_config_retire", self.module, expected_version=initial, apply=True)
        self.assertEqual(ManagedConfigVersion.objects.count(), 1)

        applied = self.run_json("managed_config_retire", self.module, expected_version=initial, apply=True)
        self.assertTrue(applied["ready_to_remove"])
        self.assertEqual(config_store.get_published_configuration().overrides, self.unrelated)
        self.assertEqual(ManagedConfigDraft.objects.count(), 1)
        self.assertEqual(ManagedConfigVersion.objects.count(), 2)
        audit = AuditEvent.objects.get(data__operation="managed_config_retire")
        self.assertEqual(audit.data["module"], self.module)
        with self.assertRaises(CommandError):
            call_command("managed_config_retire", self.module, expected_version=initial, apply=True)
        self.assertEqual(ManagedConfigVersion.objects.count(), 2)

        self.install.return_value = ()
        report = self.run_json("managed_config_preflight", expected_version=applied["published_version"])
        self.assertTrue(report["ok"])
        self.assertTrue(any(item.get("revision") == "history" and item["status"] == "warning"
                            for item in report["checks"]))
        self.assertTrue(any(item.get("revision") == "draft" and item["status"] == "warning"
                            for item in report["checks"]))
        compatibility = history_compatibility(self.actor, [initial, applied["published_version"]])
        self.assertTrue(compatibility[initial])
        self.assertEqual(compatibility[applied["published_version"]], [])
        with self.assertRaises(config_store.ConfigStoreIntegrityError):
            config_store.rollback(self.actor, initial, expected_version=applied["published_version"])

    def test_rename_previews_and_publishes_an_explicit_non_secret_mapping(self):
        initial = self.publish({**self.unrelated, self.caption: "Original fixture caption"})
        options = {"rename": [f"{self.caption}={self.new_caption}"], "expected_version": initial}
        plan = self.run_json("managed_config_migrate", self.module, **options)
        self.assertEqual(plan["mappings"], [{"source": self.caption, "target": self.new_caption,
                                             "published": True, "deployed": False}])
        self.assertEqual(plan["blocking_checks"], [])
        self.assertNotIn("Original fixture caption", json.dumps(plan))
        self.assertEqual(config_store.get_published_version(), initial)
        report = self.run_json("managed_config_migrate", self.module, **options, apply=True)
        self.assertEqual(report["published_version"], initial + 1)
        self.assertEqual(config_store.get_published_configuration().overrides,
                         {**self.unrelated, self.new_caption: "Original fixture caption"})
        self.assertTrue(AuditEvent.objects.filter(data__operation="managed_config_migrate").exists())
        with self.assertRaises(CommandError):
            self.run_json("managed_config_migrate", self.module, **options, apply=True)

    def test_rename_reports_manual_cases_without_partial_publication(self):
        self.baseline._config["extensions"] = {self.module: {"endpoint": "deployment.invalid"}}
        initial = self.publish({self.endpoint: "old.invalid", self.credential: "hidden-token-value",
                                self.caption: "Existing caption", self.new_caption: "Occupied target"})
        for source, target, expected in (
            (self.caption, self.new_caption, "managed.target_conflict"),
            (self.caption, self.count, "managed.field_type"),
            (self.credential, self.caption, "managed.secret_rename"),
            (self.endpoint, f"extensions.{self.module}.missing", "managed.field_unavailable"),
            (self.endpoint, self.new_endpoint, "managed.credential_destination"),
        ):
            with self.subTest(source=source, target=target):
                for apply in (True, False):
                    output = StringIO()
                    with self.assertRaises(CommandError):
                        call_command("managed_config_migrate", self.module, rename=[f"{source}={target}"],
                                     expected_version=initial, apply=apply, json=True, stdout=output)
                    self.assertNotIn("hidden-token-value", output.getvalue())
                    self.assertEqual(json.loads(output.getvalue())["blocking_checks"][0]["id"], expected)
        self.assertEqual(config_store.get_published_version(), initial)

    @override_settings(SSPP_MANAGED_CONFIG=False)
    def test_disabled_preflight_never_accesses_storage(self):
        with self.assertNumQueries(0):
            report = self.run_json("managed_config_preflight", expected_version=0)
        self.assertEqual(report["published_version"], 0)
        self.assertTrue(report["ok"])
