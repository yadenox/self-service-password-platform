import os
import secrets
import socket
import ssl
import subprocess
import time
from ipaddress import ip_address
from pathlib import Path
from tempfile import TemporaryDirectory

from ldap3 import BASE, NONE, Connection, Server, Tls
from ldap3.core.exceptions import LDAPSocketOpenError


HOST = "localhost"
LISTEN = "127.0.0.1"
SUFFIX = "dc=sspp,dc=invalid"
PEOPLE = f"ou=people,{SUFFIX}"
GROUPS = f"ou=groups,{SUFFIX}"
ADMIN = f"cn=fixture-admin,{SUFFIX}"
OPERATOR = f"cn=password-operator,{SUFFIX}"
OPERATOR_GROUP = f"cn=password-operators,{GROUPS}"
READER = f"cn=read-only,{SUFFIX}"
POLICY = f"cn=policy,{SUFFIX}"


class OpenLDAPLab:
    def __init__(self, stack, prefix, *, ppolicy=True, host=HOST, listen=LISTEN,
                 port=0, operator_password=None):
        self.path = Path(stack.enter_context(TemporaryDirectory(prefix="sspp-openldap-")))
        self.ca = self.path / "ca.pem"
        self.access_log = self.path / "slapd.log"
        self.secrets = {dn: secrets.token_urlsafe(24) for dn in (ADMIN, OPERATOR, READER)}
        if operator_password is not None:
            self.secrets[OPERATOR] = operator_password
        self.ppolicy = ppolicy
        self.host = host

        addresses = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        if not ip_address(listen).is_loopback or any(not ip_address(result[4][0]).is_loopback for result in addresses):
            raise RuntimeError("The lab requires loopback addresses")
        self._make_certificates()
        with socket.socket() as probe:
            probe.bind((listen, port))
            self.port = probe.getsockname()[1]

        log = stack.enter_context(self.access_log.open("w+b"))
        config = self._write_config(prefix)
        env = os.environ.copy()
        if prefix != Path("/"):
            lib_dirs = sorted((prefix / "usr/lib").glob("*-linux-gnu"))
            env["LD_LIBRARY_PATH"] = os.pathsep.join(map(str, lib_dirs))
        self.daemon = subprocess.Popen(
            [str(prefix / "usr/sbin/slapd"), "-f", str(config),
             "-h", f"ldaps://{listen}:{self.port}/", "-d", "stats"],
            stdout=log, stderr=log, env=env, cwd=self.path,
        )
        stack.callback(self.stop)
        deadline = time.monotonic() + 8
        startup_error = None
        while time.monotonic() < deadline and self.daemon.poll() is None:
            try:
                with self.connection(ADMIN) as conn:
                    self._populate(conn)
                return
            except LDAPSocketOpenError as error:
                startup_error = error
                time.sleep(0.05)
        log.seek(0, os.SEEK_END)
        log.seek(max(0, log.tell() - 4096))
        raise RuntimeError(
            f"Temporary slapd did not start: {log.read().decode(errors='replace')}"
        ) from startup_error

    def stop(self):
        if self.daemon.poll() is not None:
            return
        self.daemon.terminate()
        try:
            self.daemon.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.daemon.kill()
            self.daemon.wait()

    def _make_certificates(self):
        try:
            ip_address(self.host)
        except ValueError:
            alt_name = f"DNS:{self.host}"
        else:
            alt_name = f"IP:{self.host}"
        extensions = self.path / "server.ext"
        extensions.write_text(f"subjectAltName={alt_name}\nextendedKeyUsage=serverAuth\n")
        # Use one CA extension section even on systems with a default v3_ca profile.
        (self.path / "ca.cnf").write_text(
            "[req]\ndistinguished_name=dn\nx509_extensions=ca\n[dn]\n[ca]\n"
            "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n"
            "subjectKeyIdentifier=hash\n"
        )
        commands = [
            ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", "/CN=SSPP temporary test CA", "-keyout", "ca.key", "-out", "ca.pem",
             "-config", "ca.cnf"],
            ["req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={self.host}",
             "-keyout", "server.key", "-out", "server.csr"],
            ["x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
             "-CAcreateserial", "-out", "server.pem", "-days", "1", "-extfile", "server.ext"],
        ]
        for args in commands:
            subprocess.run(["openssl", *args], cwd=self.path, check=True, capture_output=True)

    def _write_config(self, prefix):
        db = self.path / "mdb"
        db.mkdir()
        schema = prefix / "etc/ldap/schema"
        module_dir = prefix / "usr/lib/ldap"
        # OpenLDAP 2.4 ships the policy schema separately. Newer overlays provide it.
        policy_file = schema / "ppolicy.schema"
        policy_schema = f'include "{policy_file}"' if self.ppolicy and policy_file.is_file() else ""
        policy_module = "moduleload ppolicy.so" if self.ppolicy else ""
        policy_settings = f"overlay ppolicy\nppolicy_default {POLICY}" if self.ppolicy else ""
        lock_access = f'''access to dn.exact="uid=no-unlock,{PEOPLE}" attrs=pwdAccountLockedTime
    by dn.exact="{OPERATOR}" read
    by * none
access to dn.subtree="{PEOPLE}" attrs=pwdAccountLockedTime
    by dn.exact="{OPERATOR}" write
    by dn.exact="{READER}" read
    by * none''' if self.ppolicy else ""
        config = self.path / "slapd.conf"
        config.write_text(f'''include "{schema / 'core.schema'}"
include "{schema / 'cosine.schema'}"
include "{schema / 'inetorgperson.schema'}"
{policy_schema}
pidfile "{self.path / 'slapd.pid'}"
argsfile "{self.path / 'slapd.args'}"
modulepath "{module_dir}"
moduleload back_mdb.so
{policy_module}
TLSCACertificateFile "{self.ca}"
TLSCertificateFile "{self.path / 'server.pem'}"
TLSCertificateKeyFile "{self.path / 'server.key'}"
security simple_bind=128
database mdb
maxsize 10485760
suffix "{SUFFIX}"
rootdn "{ADMIN}"
rootpw "{self.secrets[ADMIN]}"
directory "{db}"
access to dn.subtree="{PEOPLE}" attrs=userPassword
    by dn.exact="{OPERATOR}" =mwx
    by self =wx
    by anonymous auth
    by * none
access to attrs=userPassword
    by anonymous auth
    by * none
{lock_access}
access to dn.exact="uid=hidden-id,{PEOPLE}" attrs=entryUUID
    by * none
access to dn.exact="{OPERATOR}"
    by self read
    by * none
access to dn.exact="{POLICY}"
    by dn.exact="{OPERATOR}" read
    by * none
access to dn.subtree="{GROUPS}"
    by dn.exact="{OPERATOR}" read
    by * none
access to dn.subtree="{PEOPLE}"
    by dn.exact="{OPERATOR}" read
    by dn.exact="{READER}" read
    by self read
    by * none
{policy_settings}
''', encoding="utf-8")
        return config

    def _populate(self, conn):
        self.add(conn, SUFFIX, ["top", "domain"], dc="sspp")
        self.add(conn, PEOPLE, ["organizationalUnit"], ou="people")
        self.add(conn, GROUPS, ["organizationalUnit"], ou="groups")
        for dn, name in ((OPERATOR, "password-operator"), (READER, "read-only")):
            self.add(conn, dn, ["organizationalRole", "simpleSecurityObject"],
                     cn=name, userPassword=self.secrets[dn])
        self.add(conn, OPERATOR_GROUP, ["groupOfNames"], cn="password-operators", member=OPERATOR)
        if self.ppolicy:
            self.add(conn, POLICY, ["person", "pwdPolicy"], cn="policy", sn="Synthetic",
                     pwdAttribute="userPassword", pwdLockout="TRUE", pwdMaxFailure="3",
                     pwdSafeModify="TRUE", pwdAllowUserChange="TRUE")

    @staticmethod
    def add(conn, dn, classes, **attrs):
        if not conn.add(dn, object_class=classes, attributes=attrs):
            raise AssertionError(f"Could not create fixture entry: {conn.result}")

    @staticmethod
    def dn(username):
        return f"uid={username},{PEOPLE}"

    def add_person(self, conn, username, password, *, dn=None, **attrs):
        dn = dn or self.dn(username)
        self.add(conn, dn, ["inetOrgPerson"], uid=username, cn=username,
                 sn="Synthetic", userPassword=password, **attrs)
        return dn

    def connection(self, dn, password=None, *, auto_bind=True):
        server = Server(self.host, self.port, use_ssl=True, get_info=NONE, connect_timeout=2,
                        tls=Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=str(self.ca)))
        return Connection(server, user=dn, password=password or self.secrets[dn],
                          auto_bind=auto_bind, receive_timeout=2)

    def attribute(self, dn, name):
        with self.connection(ADMIN) as conn:
            conn.search(dn, "(objectClass=*)", search_scope=BASE, attributes=[name])
            assert len(conn.entries) == 1, conn.result
            return conn.entries[0][name].raw_values

    def adapter_config(self, account=OPERATOR):
        return {
            "ldap.host": self.host,
            "ldap.port": self.port,
            "ldap.use_ssl": True,
            "ldap.base_dn": PEOPLE,
            "ldap.login_user": account,
            "ldap.login_password": self.secrets[account],
            "ldap.connection_timeout": 2,
            "ldap.response_timeout": 2,
            "ldap.openldap.tls.validate": "required",
            "ldap.openldap.tls.ca_certs_file": str(self.ca),
            "ldap.openldap.ppolicy": {"enabled": self.ppolicy},
            "ldap.openldap.account_status": {
                "disable_detection": [
                    {"attribute": "description", "check": "value", "disabled_values": ["disabled"]},
                ],
            },
        }
