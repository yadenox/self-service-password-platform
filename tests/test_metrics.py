import os
import subprocess
import sys
from datetime import timedelta
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.cache import cache
from django.http import HttpResponse
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.control.lockout_models import LockoutEvent
from apps.password_manager import metrics
from utils.config.django_defaults import BASE_DIR


TOKEN = "metrics-fixture-unique-secret-value-42"
PRIVATE_VALUE = "integration-secret-account-and-password"
AUTHORIZATION = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}


def scrape():
    return Client().get("/metrics", secure=True, **AUTHORIZATION)


class MetricsEndpointTests(SimpleTestCase):
    def test_disabled_is_not_found_even_with_correct_token(self):
        with override_settings(METRICS_ENABLED=False, METRICS_TOKEN=TOKEN):
            self.assertEqual(scrape().status_code, 404)

    @override_settings(METRICS_ENABLED=True, METRICS_TOKEN=TOKEN)
    def test_scraping_requires_bearer_and_does_not_echo_credentials(self):
        client = Client()
        for authorization in ("", f"Basic {TOKEN}", f"Bearer {PRIVATE_VALUE}"):
            response = client.get("/metrics", secure=True, HTTP_AUTHORIZATION=authorization)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")
            self.assertNotIn(TOKEN, response.content.decode())
            self.assertNotIn(PRIVATE_VALUE, response.content.decode())
        response = scrape()
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertIn("sspp_application_available 1.0", response.content.decode())
        self.assertNotIn(TOKEN, response.content.decode())

    @override_settings(METRICS_ENABLED=True, METRICS_TOKEN=TOKEN)
    def test_write_http_and_authentication_metrics_use_fixed_outcomes(self):
        response = Client().post("/api/password/change", {"username": PRIVATE_VALUE}, secure=True)
        self.assertFalse(response.json()["success"])

        @metrics.observe_authentication
        def oauth_callback():
            result = HttpResponse(status=302)
            result.sspp_metric_outcome = ("failure", PRIVATE_VALUE)
            return result

        self.assertEqual(oauth_callback().status_code, 302)
        metrics.record_directory_write("unlock", "unknown", 3009)
        metrics.record_notification_delivery("operation", "sent", 2)
        metrics.record_notification_delivery(PRIVATE_VALUE, "failed")
        contents = scrape().content.decode()
        self.assertNotIn('python_info', contents)
        self.assertIn('sspp_http_requests_total{route="write",status="2xx"}', contents)
        self.assertIn('sspp_write_requests_total{category="input",operation="change",result="failure"}', contents)
        self.assertIn('sspp_write_request_duration_seconds_count{operation="change",result="failure"}', contents)
        self.assertIn('sspp_authentication_attempts_total{category="other",result="failure"}', contents)
        self.assertIn('sspp_authentication_duration_seconds_count{result="failure"}', contents)
        self.assertIn('sspp_directory_writes_total{category="unknown_result",operation="unlock",result="unknown"}', contents)
        self.assertIn('sspp_notification_deliveries_total{kind="operation",result="sent"}', contents)
        self.assertNotIn(PRIVATE_VALUE, contents)

    @override_settings(METRICS_ENABLED=True, METRICS_TOKEN=TOKEN)
    def test_successful_unlocks_use_a_realm_scoped_cache_key(self):
        with patch.object(cache, "add", side_effect=[True, False, True]) as add:
            with patch.object(metrics, "current_realm", side_effect=["east", "east", "west"]):
                for _ in range(3):
                    metrics.record_account_unlock(PRIVATE_VALUE)
        first, repeat, other = [call.args[0] for call in add.call_args_list]
        self.assertEqual(first, repeat)
        self.assertNotEqual(first, other)
        self.assertNotIn(PRIVATE_VALUE, first)
        self.assertEqual(add.call_args.kwargs["timeout"], 24 * 60 * 60)
        contents = scrape().content.decode()
        self.assertIn('sspp_account_unlocks_total{recurrence="repeat"}', contents)
        self.assertNotIn(PRIVATE_VALUE, contents)

    @override_settings(METRICS_ENABLED=True, METRICS_TOKEN=TOKEN)
    def test_expiry_delivery_uses_shared_cache_instead_of_process_local_count(self):
        with (
            patch.object(metrics, "_shared_redis", return_value=True),
            patch.object(cache, "add", return_value=False),
            patch.object(cache, "incr") as increment,
            patch.object(cache, "get_many", return_value={"metrics:expiry_delivery:sent": 5}),
        ):
            metrics.record_notification_delivery("expiry", "sent", 2)
            contents = scrape().content.decode()
        increment.assert_called_once_with("metrics:expiry_delivery:sent", 2)
        self.assertIn('sspp_expiry_notification_deliveries_total{result="sent"} 5.0', contents)
        self.assertIn('sspp_expiry_notification_deliveries_total{result="failed"} 0.0', contents)
        self.assertNotIn("sspp_expiry_notification_deliveries", scrape().content.decode())

    def test_multiprocess_scrape_aggregates_counts_from_two_processes(self):
        setup = (
            "from django.conf import settings\n"
            "settings.configure(METRICS_ENABLED=True)\n"
            "from apps.password_manager import metrics\n"
        )
        record = setup + 'metrics.record_directory_write("change", "success")'
        scrape_metrics = setup + 'print(metrics.generate_latest(metrics._scrape_registry()).decode())'
        with TemporaryDirectory() as directory:
            environ = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": directory, "PYTHONDONTWRITEBYTECODE": "1"}
            for script in (record, record, scrape_metrics):
                result = subprocess.run(
                    [sys.executable, "-c", script], cwd=BASE_DIR, env=environ, capture_output=True,
                    encoding="utf-8", timeout=15, check=True,
                )
        self.assertIn('sspp_directory_writes_total{category="none",operation="change",result="success"} 2.0', result.stdout)
        self.assertEqual(result.stdout.count("# HELP sspp_directory_writes_total"), 1)


class LockoutMetricsTests(TestCase):
    @override_settings(METRICS_ENABLED=True, METRICS_TOKEN=TOKEN, CONTROL_ENABLED=True)
    def test_shared_lockout_metric_counts_only_repeated_accounts_per_realm(self):
        now = timezone.now()
        for index, (realm, account, hours) in enumerate((
            ("east", PRIVATE_VALUE, 1), ("east", PRIVATE_VALUE, 2),
            ("west", PRIVATE_VALUE, 3), ("east", "different", 2),
            ("east", "different", 25),
        )):
            LockoutEvent.objects.create(
                realm=realm, kind=LockoutEvent.Kind.AD, occurred_at=now - timedelta(hours=hours),
                fingerprint=str(index), account_key=account,
            )
        contents = scrape().content.decode()
        self.assertIn("sspp_repeated_lockout_accounts 1.0", contents)
        self.assertNotIn(PRIVATE_VALUE, contents)
        self.assertNotIn("east", contents)
