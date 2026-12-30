import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml
from django.test import SimpleTestCase


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class DeploymentTests(SimpleTestCase):
    def test_compose_setup_is_local_and_reuses_the_application_control_volume(self):
        regular = yaml.safe_load((PROJECT_ROOT / "docker-compose.yaml").read_text(encoding="utf-8"))
        setup = yaml.safe_load((PROJECT_ROOT / "docker-compose.setup.yaml").read_text(encoding="utf-8"))

        self.assertNotIn("setup", regular["services"])
        self.assertEqual(set(setup["services"]), {"setup"})
        wizard = setup["services"]["setup"]
        self.assertEqual(wizard["command"], ["python", "-m", "apps.setup", "--bind", "0.0.0.0", "--port", "8765"])
        self.assertEqual(wizard["ports"], ["127.0.0.1:8765:8765"])
        self.assertEqual(wizard["environment"]["SSPP_MANAGED_CONFIG"], "0")
        self.assertTrue(wizard["healthcheck"]["disable"])
        self.assertNotIn("depends_on", wizard)
        self.assertFalse(any(mount["target"] == "/run/sspp/config.yaml" for mount in wizard["volumes"]))

        application = regular["services"]["password-self-service"]
        self.assertEqual(wizard["env_file"], application["env_file"])
        self.assertEqual(setup["volumes"], regular["volumes"])
        control_mount = {"type": "volume", "source": "control-data", "target": "/var/lib/sspp"}
        self.assertIn(control_mount, wizard["volumes"])
        self.assertIn(control_mount, application["volumes"])

    def test_wsgi_access_log_excludes_query_and_headers(self):
        config = runpy.run_path(str(PROJECT_ROOT / "run/gunicorn_conf.py"))

        self.assertEqual(config["wsgi_app"], "config.wsgi:application")
        self.assertEqual(config["forwarded_allow_ips"], "")
        self.assertTrue(config["control_socket_disable"])
        self.assertIn("%(U)s", config["access_log_format"])
        for atom in ("%(r)s", "%(q)s", "%(f)s", "%({"):
            self.assertNotIn(atom, config["access_log_format"])

    def test_expiry_worker_is_an_optional_compose_service_with_shared_configuration(self):
        compose = yaml.safe_load((PROJECT_ROOT / "docker-compose.yaml").read_text(encoding="utf-8"))
        app = compose["services"]["password-self-service"]
        scheduler = compose["services"]["expiry-scheduler"]
        self.assertEqual(scheduler["profiles"], ["expiry"])
        self.assertEqual(scheduler["command"], ["python", "manage.py", "schedule_expiry", "--source", "compose"])
        self.assertEqual(scheduler["environment"], app["environment"])
        self.assertNotIn("SSPP_MANAGED_CONFIG", scheduler["environment"])
        self.assertEqual(scheduler["volumes"], app["volumes"])
        self.assertNotIn("ports", scheduler)

    def test_memory_cache_guard_checks_actual_worker_count(self):
        config = runpy.run_path(str(PROJECT_ROOT / "run/gunicorn_conf.py"))
        two_workers = SimpleNamespace(cfg=SimpleNamespace(workers=2))

        with self.assertRaisesRegex(RuntimeError, "exactly one Gunicorn worker"):
            config["on_starting"](two_workers)

    def test_application_probe_uses_the_public_host_over_loopback(self):
        probe = runpy.run_path(str(PROJECT_ROOT / "run/healthcheck.py"))

        with (
            patch.dict("os.environ", {
                "HOME_URL": "https://pwd.example.test:8443", "ENABLE_HTTPS": "true", "DJANGO_PORT": "9001",
            }),
            patch("http.client.HTTPConnection") as connection_class,
        ):
            connection = connection_class.return_value
            connection.getresponse.return_value.status = 200
            self.assertEqual(probe["main"](), 0)
            connection_class.assert_called_once_with("127.0.0.1", 9001, timeout=3)
            connection.request.assert_called_once_with(
                "GET", "/healthz", headers={"Host": "pwd.example.test:8443", "X-Forwarded-Proto": "https"}
            )
