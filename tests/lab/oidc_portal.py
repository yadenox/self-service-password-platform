import json
import re
import secrets
import ssl
import sys
import threading
import time
from base64 import b64encode, urlsafe_b64encode
from contextlib import nullcontext
from email import policy
from email.parser import BytesParser
from hashlib import sha256
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
import requests
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.lab.loopback_smtp import LoopbackSMTP
from tests.lab.openldap import HOST, LISTEN
from tests.lab.openldap_integration import OpenLDAPLabTestCase, post_form


USERNAME = "oidc-employee"
EMAIL = f"{USERNAME}@sspp.invalid"
OTHER_EMAIL = "another-employee@sspp.invalid"
MAIL_SENDER = "password-service@sspp.invalid"
CLIENT_ID = "sspp-local-oidc"
KEY_ID = "sspp-local-signing-key"


class IssuerHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def json_response(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        issuer = self.server
        if url.path == "/.well-known/openid-configuration":
            self.json_response({
                "issuer": issuer.origin, "authorization_endpoint": f"{issuer.origin}/authorize",
                "token_endpoint": f"{issuer.origin}/token", "jwks_uri": f"{issuer.origin}/jwks",
                "response_types_supported": ["code"], "id_token_signing_alg_values_supported": ["RS256"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["client_secret_basic"],
                "authorization_response_iss_parameter_supported": True,
            })
        elif url.path == "/jwks":
            self.json_response({"keys": [issuer.jwk]})
        elif url.path == "/authorize":
            params = {key: values[0] for key, values in parse_qs(url.query).items() if len(values) == 1}
            if (params.get("response_type") != "code" or params.get("client_id") != CLIENT_ID
                    or params.get("code_challenge_method") != "S256" or "openid" not in params.get("scope", "").split()
                    or not all(params.get(key) for key in ("nonce", "state", "code_challenge"))
                    or params.get("redirect_uri") != issuer.redirect_uri):
                self.send_error(400)
                return
            code = secrets.token_urlsafe(24)
            issuer.codes[code] = params
            callback = urlencode({"code": code, "state": params["state"], "iss": issuer.origin})
            self.send_response(302)
            self.send_header("Location", f"{issuer.redirect_uri}&{callback}")
            self.end_headers()
        else:
            self.send_error(404)

    def do_POST(self):
        issuer = self.server
        if self.path != "/token" or self.headers.get("Authorization") != issuer.client_authorization:
            self.send_error(401)
            return
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        fields = {key: values[0] for key, values in parse_qs(body).items() if len(values) == 1}
        pending = issuer.codes.pop(fields.get("code"), {})
        verifier = fields.get("code_verifier", "")
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        if (not pending or fields.get("grant_type") != "authorization_code"
                or fields.get("redirect_uri") != pending["redirect_uri"]
                or not re.fullmatch(r"[a-zA-Z0-9._~-]{43,128}", verifier)
                or challenge != pending["code_challenge"]):
            self.send_error(400)
            return
        now = int(time.time())
        id_token = jwt.encode({
            "iss": issuer.origin, "aud": CLIENT_ID, "sub": "sspp-lab-subject",
            "iat": now, "exp": now + 120, "nonce": pending["nonce"],
            "email": EMAIL, "email_verified": True,
        }, issuer.key, algorithm="RS256", headers={"kid": KEY_ID})
        issuer.exchanges += 1
        self.json_response({"id_token": id_token, "access_token": secrets.token_urlsafe(24), "token_type": "Bearer"})


class LoopbackIssuer(ThreadingHTTPServer):
    def __init__(self, lab, client_secret):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        self.jwk.update(kid=KEY_ID, use="sig", alg="RS256")
        self.client_authorization = "Basic " + b64encode(f"{CLIENT_ID}:{client_secret}".encode()).decode()
        self.redirect_uri = f"https://{HOST}/resetPassword?entry=default.oidc"
        self.codes = {}
        self.exchanges = 0
        super().__init__((LISTEN, 0), IssuerHandler)
        self.origin = f"https://{HOST}:{self.server_port}"
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(lab.path / "server.pem", lab.path / "server.key")
        self.socket = context.wrap_socket(self.socket, server_side=True)

    def start(self):
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=5)


def exercise_portal():
    from config.wsgi import application
    from django.conf import settings
    from django.test import Client
    from django.urls import reverse

    from apps.password_manager.response_handler import SessionManager

    assert callable(application) and settings.LDAP_STARTUP_CHECK_MODE == "strict"
    inputs = json.load(sys.stdin)
    browser = Client(enforce_csrf_checks=True, HTTP_HOST=HOST)
    login = browser.get(reverse("login"), secure=True)
    assert login.status_code == 200 and b'id="directory-password"' not in login.content
    button = re.search(r'<a class="service-button primary full login-method" href="([^"]+)"', login.content.decode())
    assert button and 'provider=oidc' in button[1]
    page = browser.get(unescape(button[1]), secure=True)
    assert page.status_code == 200, getattr(page, "url", page.status_code)
    oauth = json.loads(re.search(rb'<script id="oauth-config" type="application/json">(.*?)</script>', page.content)[1])
    authorize = oauth["authorization_url"]
    assert urlsplit(authorize).netloc == urlsplit(inputs["issuer"]).netloc
    response = requests.get(authorize, allow_redirects=False, timeout=3)
    assert response.status_code == 302, response.status_code
    callback = urlsplit(response.headers["Location"])
    assert callback.netloc == HOST
    accepted = browser.get(f"{callback.path}?{callback.query}", secure=True)
    assert accepted.status_code == 302 and accepted.url == reverse("serviceCenter"), accepted.url
    center = browser.get(accepted.url, secure=True)
    assert center.status_code == 200 and b"data-employee-center" in center.content
    grant = browser.session[SessionManager.OAUTH_AUTH_SESSION_KEY]
    assert grant["stable_id"] == inputs["stable_id"] and grant["provider"] == "oidc"

    form = browser.get(reverse("resetPassword"), secure=True)
    assert form.status_code == 200 and b'name="email_code"' in form.content
    code = re.search(rb'name="code" value="([A-Za-z0-9_-]+)"', form.content)[1].decode()
    authorization = {"username": USERNAME, "code": code}
    exercise_email_reset(browser, authorization, inputs)


def exercise_email_reset(browser, authorization, inputs):
    from django.conf import settings
    from django.core import mail
    from django.test import override_settings

    smtp_mailbox = inputs.get("smtp_mailbox")
    if smtp_mailbox:
        assert settings.EMAIL_BACKEND == "django.core.mail.backends.smtp.EmailBackend"
        assert settings.EMAIL_USE_SSL is True and settings.PASSWORD_OPERATION_NOTIFICATIONS_ENABLED is True
        outgoing = nullcontext()
    else:
        outgoing = override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")

    def messages():
        parser = BytesParser(policy=policy.default)
        if smtp_mailbox:
            return [parser.parsebytes(path.read_bytes()) for path in sorted(Path(smtp_mailbox).glob("*.eml"))]
        return [parser.parsebytes(item.message().as_bytes()) for item in getattr(mail, "outbox", [])]

    new_password = inputs["new_password"]
    reset_fields = {**authorization, "new_password": new_password, "confirm_password": new_password}
    with outgoing:
        denied = post_form(browser, "api_reset_password", reset_fields)
        assert denied["success"] is False and denied["error_code"] == "FACTORS_NOT_VERIFIED", denied.get("error_code")
        assert not messages()
        sent = post_form(browser, "factor_email_send", {**authorization, "email": OTHER_EMAIL})
        assert sent["success"] is True, sent.get("error_code")
        verification, = messages()
        assert verification["To"].addresses[0].addr_spec == EMAIL and len(verification["To"].addresses) == 1
        assert verification["Subject"] == "账号自助服务验证码"
        email_code = re.search(r"\b[0-9]{6}\b", verification.get_content())[0]
        verified = post_form(browser, "factor_email_verify", {**authorization, "email_code": email_code})
        assert verified["success"] is True and verified["data"]["verified"] is True, verified.get("error_code")
        assert len(messages()) == 1

        reset = post_form(browser, "api_reset_password", reset_fields)
        assert reset["success"] is True and reset["data"]["authorization_consumed"] is True, reset.get("error_code")
        delivered = messages()
        if smtp_mailbox:
            assert len(delivered) == 2
            notice = delivered[1]
            assert tuple(address.addr_spec for address in notice["To"].addresses) == (EMAIL,)
            assert notice["Subject"] == "密码重置通知"
            body = notice.get_content()
            assert "您的企业账号密码已重置。" in body and "请联系 IT 服务台" in body
            assert new_password.strip() not in body and email_code not in body
        else:
            assert len(delivered) == 1
        replay = post_form(browser, "api_reset_password", reset_fields)
        assert replay["success"] is False, replay.get("error_code")
        assert len(messages()) == len(delivered)


class OIDCPortalOpenLDAPTests(OpenLDAPLabTestCase):
    def test_https_oidc_login_email_verification_and_real_reset(self):
        self.exercise_oidc_reset()

    def test_tls_smtp_delivers_verification_and_reset_notice_once(self):
        self.person("another-employee", mail=OTHER_EMAIL)
        smtp = LoopbackSMTP(self.lab)
        smtp.start()
        self.addCleanup(smtp.stop)
        self.exercise_oidc_reset(smtp=smtp)
        self.assertEqual(smtp.envelopes, [(MAIL_SENDER, (EMAIL,)), (MAIL_SENDER, (EMAIL,))])

    def exercise_oidc_reset(self, smtp=None):
        dn, old = self.person(USERNAME, mail=EMAIL)
        new = self.form_password()
        self.assertTrue(self.binds(dn, old))
        client_secret = secrets.token_urlsafe(32)
        issuer = LoopbackIssuer(self.lab, client_secret)
        issuer.start()
        self.addCleanup(issuer.stop)

        def configure(config):
            self.production_ldap(self.lab, config["ldap"])
            config["auth"].update(provider="oidc", providers=["oidc"])
            config["oauth_providers"]["oidc"] = {
                "issuer": issuer.origin, "client_id": CLIENT_ID, "client_secret": client_secret,
                "allowed_email_domains": ["sspp.invalid"],
            }
            config["mfa"] = {"email": {"enabled": True}, "totp": {"enabled": False}}
            if smtp is not None:
                config["notifications"]["operations"]["enabled"] = True
                config["notifications"]["email"].update(
                    host=HOST, port=smtp.port, from_email=MAIL_SENDER, use_tls=False, use_ssl=True, timeout=3,
                )

        env = self.production_environment(configure)
        env["REQUESTS_CA_BUNDLE"] = str(self.lab.ca)
        inputs = {"issuer": issuer.origin, "stable_id": self.lab.attribute(dn, "entryUUID")[0].decode(),
                  "new_password": new}
        if smtp is not None:
            env["SSL_CERT_FILE"] = str(self.lab.ca)
            inputs["smtp_mailbox"] = str(smtp.mailbox)
        self.run_production(
            env, "-c", "from tests.lab.oidc_portal import exercise_portal\nexercise_portal()",
            input=json.dumps(inputs),
        )
        self.assertEqual(issuer.exchanges, 1)
        self.assertTrue(self.binds(dn, new))
        self.assertFalse(self.binds(dn, old))
