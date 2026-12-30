import logging
import secrets
import socket
import ssl
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import ldb
from ldap3 import NONE, SIMPLE, Connection, Server, Tls
from samba.auth import system_session
from samba.param import LoadParm
from samba.provision import provision
from samba.samdb import SamDB
from samba.sd_utils import SDUtils


HOST = "localhost"
PORT = 636
DOMAIN = "SSPP"
REALM = "SSPP.INVALID"
ROOT = "DC=sspp,DC=invalid"
EMPLOYEES = f"OU=Employees,{ROOT}"
SERVICES = f"OU=Services,{ROOT}"
OPERATOR = "lab-operator"
READER = "lab-reader"
OPERATORS = f"CN=Lab Operators,{SERVICES}"
PROTECTED = f"CN=Lab Protected,{EMPLOYEES}"
PORTAL_REVIEWERS = f"CN=Lab Portal Reviewers,{SERVICES}"
PORTAL_DISTRIBUTION = f"CN=Lab Portal Distribution,{SERVICES}"
RESET_PASSWORD = "00299570-246d-11d0-a768-00aa006e0529"
LOCKOUT_TIME = "28630ebf-41d5-11d1-a9c1-0000f80367c1"
USER_CLASS = "bf967aba-0de6-11d0-a285-00aa003049e2"


def password():
    return f"Lab-{secrets.token_urlsafe(20)}-测!"


class SambaLab:
    def __init__(self, stack):
        if {name for _, name in socket.if_nameindex()} != {"lo"}:
            raise RuntimeError("Run the Samba lab in a network namespace with only loopback")
        self.path = Path(stack.enter_context(TemporaryDirectory(prefix="sspp-samba-")))
        self.ca = self.path / "ca.pem"
        self.config = self.path / "etc" / "smb.conf"
        self.secrets = {}
        self._make_certificates()
        provision(
            logging.getLogger(__name__), system_session(), targetdir=str(self.path),
            domain=DOMAIN, realm=REALM, serverrole="active directory domain controller", dns_backend="NONE",
            hostname="sspp-dc", hostip="127.0.0.1", skip_sysvolacl=True, adprep_level=None,
        )
        self._run(
            "samba-tool", "domain", "passwordsettings", "set", f"--configfile={self.config}",
            "--min-pwd-age=0", "--account-lockout-threshold=3", "--account-lockout-duration=30",
            "--reset-account-lockout-after=30",
        )
        self._populate()
        logfile = stack.enter_context((self.path / "samba.log").open("w+b"))
        self.daemon = subprocess.Popen(
            ["samba", "--foreground", "--no-process-group", "--model=single", f"--configfile={self.config}",
             "--option=interfaces=lo", "--option=bind interfaces only=yes",
             "--option=old password allowed period=0", f"--option=tls cafile={self.ca}",
             f"--option=tls certfile={self.path / 'server.pem'}", f"--option=tls keyfile={self.path / 'server.key'}"],
            cwd=self.path, stdout=logfile, stderr=subprocess.STDOUT,
        )
        stack.callback(self.stop)
        deadline = time.monotonic() + 15
        while self.daemon.poll() is None and time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", PORT), timeout=0.25):
                    return
            except OSError:
                time.sleep(0.1)
        logfile.seek(0)
        raise RuntimeError(f"Temporary Samba DC did not start:\n{logfile.read().decode(errors='replace')}")

    def stop(self):
        if self.daemon.poll() is not None:
            return
        self.daemon.terminate()
        try:
            self.daemon.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.daemon.kill()
            self.daemon.wait()

    def _run(self, *args):
        result = subprocess.run(args, cwd=self.path, capture_output=True, text=True, timeout=90)
        if result.returncode:
            raise RuntimeError(f"Samba lab setup returned {result.returncode}:\n{result.stderr}")

    def _make_certificates(self):
        (self.path / "server.ext").write_text(f"subjectAltName=DNS:{HOST}\nextendedKeyUsage=serverAuth\n")
        self._run(
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=SSPP temporary AD test CA", "-keyout", "ca.key", "-out", "ca.pem",
            "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        )
        self._run(
            "openssl", "req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={HOST}",
            "-keyout", "server.key", "-out", "server.csr",
        )
        self._run(
            "openssl", "x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
            "-CAcreateserial", "-out", "server.pem", "-days", "1", "-extfile", "server.ext",
        )

    def _populate(self):
        lp = LoadParm()
        lp.load(str(self.config))
        db = SamDB(url=str(self.path / "private" / "sam.ldb"), session_info=system_session(), lp=lp)
        for ou in (EMPLOYEES, SERVICES):
            db.add({"dn": ou, "objectClass": "organizationalUnit"})

        self.accounts = {}
        for username in (OPERATOR, READER, "lab-outside"):
            self._new_user(db, username, SERVICES)
        db.add({"dn": OPERATORS, "objectClass": "group", "member": self.accounts[OPERATOR]})
        raw_sid = db.search(base=OPERATORS, scope=ldb.SCOPE_BASE, attrs=["objectSid"])[0]["objectSid"][0]
        group_sid = db.schema_format_value("objectSid", raw_sid).decode()
        acl = SDUtils(db)
        for rights, right_guid in (("CR", RESET_PASSWORD), ("WP", LOCKOUT_TIME)):
            acl.dacl_add_ace(EMPLOYEES, f"(OA;CIIO;{rights};{right_guid};{USER_CLASS};{group_sid})")
        for username in ("lab-lookup", "lab-self", "lab-wrong", "lab-reset", "lab-locked", "lab-disabled", "lab-protected"):
            self._new_user(db, username, EMPLOYEES)
        db.disable_account("(sAMAccountName=lab-disabled)")
        db.add({"dn": PROTECTED, "objectClass": "group", "member": self.accounts["lab-protected"]})
        db.add({"dn": PORTAL_REVIEWERS, "objectClass": "group", "groupType": "-2147483646",
                "sAMAccountName": "lab-portal-reviewers", "member": self.accounts["lab-lookup"]})
        db.add({"dn": PORTAL_DISTRIBUTION, "objectClass": "group", "groupType": "2",
                "sAMAccountName": "lab-portal-distribution", "member": self.accounts["lab-lookup"]})

    def _new_user(self, db, username, ou):
        secret = password()
        db.newuser(username, secret, userou=ou.removesuffix(f",{ROOT}"), mailaddress=f"{username}@sspp.invalid")
        self.secrets[username] = secret
        self.accounts[username] = f"CN={username},{ou}"

    def binds(self, account, secret):
        tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=str(self.ca))
        server = Server(HOST, port=PORT, use_ssl=True, tls=tls, get_info=NONE, connect_timeout=2)
        conn = Connection(server, user=self.accounts[account], password=secret.encode(),
                          authentication=SIMPLE, auto_referrals=False, receive_timeout=2)
        try:
            return conn.bind()
        finally:
            conn.unbind()

    def adapter_config(self, account, authentication):
        return {
            "ldap.host": HOST,
            "ldap.port": PORT,
            "ldap.use_ssl": True,
            "ldap.domain": DOMAIN,
            "ldap.base_dn": EMPLOYEES,
            "ldap.login_user": self.accounts[account] if authentication == "simple" else account,
            "ldap.login_password": self.secrets[account],
            "ldap.security.service_account_base_dn": SERVICES,
            "ldap.security.protected_groups": [PROTECTED],
            "ldap.ad.authentication": authentication,
            "ldap.ad.tls.validate": "required",
            "ldap.ad.tls.ca_certs_file": str(self.ca),
            "ldap.ad.tls.validate_hostname": True,
            "ldap.connection_timeout": 2,
            "ldap.response_timeout": 2,
        }
