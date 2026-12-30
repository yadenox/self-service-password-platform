import sys
from datetime import timedelta
from email import policy
from email.parser import BytesParser
from zoneinfo import ZoneInfo

from ldap3 import MODIFY_REPLACE
from ldap3.protocol.formatters.formatters import format_time
from redis import Redis

from tests.lab.loopback_smtp import LoopbackSMTP
from tests.lab.openldap import ADMIN, HOST, PEOPLE, POLICY
from tests.lab.openldap_integration import OpenLDAPLabTestCase
from tests.lab.redis_concurrency import redis_socket
from utils.config.django_defaults import TIME_ZONE


RECIPIENT = "expiring-employee@sspp.invalid"
SENDER = "password-service@sspp.invalid"
MAX_AGE = timedelta(days=7)


def run_reminder():
    from config.wsgi import application
    from django.core.management import call_command
    from django.test import override_settings

    assert callable(application)
    socket_path, mode = sys.argv[1:]
    with override_settings(CACHES={"default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": f"unix://{socket_path}",
    }}):
        call_command("remind_expiry", mode)


class OpenLDAPExpiryDeliveryTests(OpenLDAPLabTestCase):
    def test_preview_and_cross_process_deduplication_of_real_expiry_mail(self):
        with self.lab.connection(ADMIN) as conn:
            self.assertTrue(conn.modify(POLICY, {
                "pwdMaxAge": [(MODIFY_REPLACE, [str(int(MAX_AGE.total_seconds()))])],
            }), conn.result)
        dn, _ = self.person("expiring-employee", mail=RECIPIENT)
        disabled_dn, _ = self.person("disabled-employee", description="disabled", mail="disabled@sspp.invalid")
        no_mail_dn, _ = self.person("no-mail-employee")
        timestamps = [self.lab.attribute(entry, "pwdChangedTime") for entry in (dn, disabled_dn, no_mail_dn)]
        self.assertTrue(all(len(values) == 1 for values in timestamps))
        expiry = (format_time(timestamps[0][0]) + MAX_AGE).astimezone(ZoneInfo(TIME_ZONE))

        smtp = LoopbackSMTP(self.lab)
        smtp.start()
        self.addCleanup(smtp.stop)

        def configure(config):
            ldap = self.production_ldap(self.lab, config["ldap"])
            ldap["openldap"]["ppolicy"]["policy_dn"] = POLICY
            config["notifications"]["expiry"].update(enabled=True, base_dn=PEOPLE, days=[6, 7])
            config["notifications"]["email"].update(
                host=HOST, port=smtp.port, from_email=SENDER, use_tls=False, use_ssl=True, timeout=3,
            )

        env = self.production_environment(configure)
        env["SSL_CERT_FILE"] = str(self.lab.ca)
        with redis_socket() as socket_path, Redis(unix_socket_path=str(socket_path)) as redis:
            marker = "*:password-expiry:*"
            self.assertTrue(redis.ping())

            preview = self.remind(env, socket_path, "--dry-run")
            self.assertIn("预演完成。扫描 3，符合条件 1，已发送 0，跳过 2，重复 0，失败 0，结果未知 0。", preview)
            self.assertIn("email 候选 1，选中 1，已发送 0", preview)
            self.assertEqual(smtp.envelopes, [])
            self.assertEqual(list(redis.scan_iter(match=marker)), [])

            lock_key = ":1:password-expiry-task:default"
            self.assertTrue(redis.set(lock_key, "held-by-fixture", ex=60, nx=True))
            busy = self.remind(env, socket_path, "--send")
            self.assertIn("该目录域的提醒任务已在运行。", busy)
            self.assertEqual(smtp.envelopes, [])
            self.assertEqual(redis.get(lock_key), b"held-by-fixture")
            redis.delete(lock_key)

            delivered = self.remind(env, socket_path, "--send")
            self.assertIn("发送完成。扫描 3，符合条件 1，已发送 1，跳过 2，重复 0，失败 0，结果未知 0。", delivered)
            self.assertEqual(smtp.envelopes, [(SENDER, (RECIPIENT,))])
            keys = list(redis.scan_iter(match=marker))
            self.assertEqual(len(keys), 1)
            self.assertGreater(redis.ttl(keys[0]), 0)
            self.assertFalse(redis.exists(lock_key))

            deduplicated = self.remind(env, socket_path, "--send")
            self.assertIn("发送完成。扫描 3，符合条件 1，已发送 0，跳过 2，重复 1，失败 0，结果未知 0。", deduplicated)
            self.assertEqual(smtp.envelopes, [(SENDER, (RECIPIENT,))])
            self.assertEqual(list(redis.scan_iter(match=marker)), keys)

        message_path, = smtp.mailbox.glob("*.eml")
        message = BytesParser(policy=policy.default).parsebytes(message_path.read_bytes())
        self.assertEqual(message["Subject"], "密码到期提醒")
        self.assertEqual(tuple(address.addr_spec for address in message["To"].addresses), (RECIPIENT,))
        self.assertIn(expiry.isoformat(sep=" ", timespec="minutes"), message.get_content())

    def remind(self, env, socket_path, mode):
        return self.run_production(
            env, "-c", "from tests.lab.expiry_delivery import run_reminder\nrun_reminder()", str(socket_path), mode,
        )
