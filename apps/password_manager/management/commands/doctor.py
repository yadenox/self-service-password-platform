"""Read-only deployment preflight."""

import json
import os
import re
import ssl
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from django.core.management.base import BaseCommand, CommandError
from yaml import YAMLError

from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_defaults import BASE_DIR
from utils.config.django_runtime import build_runtime_settings, config_path, ldap_authentication_method
from utils.config.extensions import module_diagnostics
from utils.config.realms import use_realm
from utils.ldap import channel_binding
from utils.ldap.factory import LDAPFactory


LDAP_TLS_PATHS = {
    "ca_certs_file": False,
    "ca_certs_path": True,
    "local_certificate_file": False,
    "local_private_key_file": False,
}
NTLM_CHANNEL_BINDING_CHECK = "ldap.ad.ntlm_channel_binding"


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def valid_address(url, schemes):
    if not nonempty(url) or any(char.isspace() for char in url):
        return False
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme in schemes
            and bool(parsed.hostname)
            and "\\" not in parsed.hostname
            and parsed.port != 0
            and parsed.path in ("", "/")
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        return False


def ldap_host_is_valid(host):
    if not nonempty(host):
        return False
    if ":" not in host:
        return re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", host) is not None
    try:
        return ip_address(host).version == 6
    except ValueError:
        return False


def probe_ldap(config):
    """Use the runtime directory adapter in read-only mode with bounded timeouts."""
    adapter = LDAPFactory.create_adapter(read_only=True, config=config)
    adapter.connection_timeout = min(adapter.connection_timeout, 10)
    adapter.response_timeout = min(adapter.response_timeout, 10)
    adapter.read_server_info = False
    with adapter:
        return adapter.probe_base(), adapter.connection_info().get("role")


class Command(BaseCommand):
    help = "只读检查部署配置。使用 --online 可检查 LDAPS 绑定和搜索范围。"
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", help="输出 JSON 检查报告。")
        parser.add_argument("--online", action="store_true", help="检查 LDAPS 绑定和搜索范围。")
        parser.add_argument("--realm", help="选择 --online 探测的目录域。")
        parser.add_argument("--tls-dir", type=Path, help="检查代理所用证书与私钥的本地目录。")

    def handle(self, *args, **options):
        report = DeploymentChecks(Path(BASE_DIR), os.environ).run(
            online=options["online"], tls_dir=options["tls_dir"], realm=options["realm"]
        )
        if options["json"]:
            self.stdout.write(json.dumps(report, ensure_ascii=False))
        else:
            self.stdout.write("部署预检（联网）" if options["online"] else "部署预检（离线）")
            for item in report["checks"]:
                self.stdout.write(f"[{item['status'].upper()}] {item['id']}  {item['message']}")
            self.stdout.write("预检通过。" if report["ok"] else "预检失败。")
        if not report["ok"]:
            raise CommandError("部署预检发现错误，请查看检查报告。", returncode=1)


class DeploymentChecks:
    def __init__(self, root, environ):
        self.root = root
        self.environ = environ
        self.config = ConfigManager()
        self.results = {}

    def add(self, check_id, status, message):
        self.results.setdefault(check_id, {"id": check_id, "status": status, "message": message})

    def has_errors(self):
        return any(result["status"] == "error" for result in self.results.values())

    def run(self, online, tls_dir, realm):
        if not self.load_config():
            self.add("ldap.online", "skip", "应用配置不可用，已跳过目录探测。")
            return self.report(online)

        for item in module_diagnostics(self.config):
            self.add(f"{item['path']}.{item['code']}", item["severity"], item["message"])
        runtime = self.check_runtime()
        self.check_proxy()
        self.check_local_paths(tls_dir)
        if runtime:
            self.check_database(runtime["DATABASES"]["default"])

        names = self.check_realms()
        if realm is not None and realm not in names:
            self.add("realm", "error", "请选择已配置的目录域。")
        elif online and len(names) > 1 and realm is None:
            self.add("realm", "error", "多域部署需通过 --realm 指定要探测的目录域。")
        if not online:
            self.add("ldap.online", "skip", "加上 --online 可以检查 LDAPS 绑定及搜索范围。")
        elif self.has_errors():
            self.add("ldap.online", "skip", "修复静态检查中的错误后再运行目录探测。")
        else:
            selected_realm = realm or names[0]
            with use_realm(selected_realm, config=self.config):
                self.check_ldap_online()
        return self.report(online)

    def report(self, online):
        return {
            "mode": "online" if online else "offline",
            "ok": not self.has_errors(),
            "checks": list(self.results.values()),
        }

    def load_config(self):
        try:
            self.config.load_config(config_path(self.environ), self.environ)
        except ConfigurationError as error:
            self.add(error.field, "error", str(error))
            return False
        except (RecursionError, TypeError, ValueError, YAMLError):
            self.add("configuration.yaml", "error", "无法读取应用配置中的 YAML 数据。")
            return False
        self.add("config", "ok", "应用配置可读取，YAML 语法和环境变量替换通过。")
        return True

    def check_runtime(self):
        try:
            self.config.validate()
            runtime = build_runtime_settings(self.config, self.environ)
        except ConfigurationError as error:
            self.add(error.field, "error", str(error))
            return None
        except (OSError, ValueError):
            self.add("runtime", "error", "无法读取启动配置所引用的本地资源。")
            return None
        else:
            self.add("runtime", "ok", "Django、认证、缓存与数据库通过启动配置校验。")
            if self.config.get("cache.backend", "memory").lower() == "memory":
                self.add("cache.memory", "warning", "内存缓存仅在单个进程内共享，会话和限流依赖该进程。")
            if self.environ.get("ENABLE_HTTPS") == "true" and not runtime["TRUST_PROXY_HEADERS"]:
                self.add("app.trust_proxy_headers", "warning", "若 HTTPS 由可信反向代理终止，请核对代理转发头与应用设置。")
            return runtime

    def check_realms(self):
        try:
            names = self.config.realm_names()
        except ConfigurationError as error:
            self.add(error.field, "error", str(error))
            return []

        for name in names:
            if self.config.has_realms and not isinstance(self.config.get(f"realms.{name}"), dict):
                self.add(f"realms.{name}.configuration", "error", "目录域必须为映射。")
                continue
            with use_realm(name, config=self.config):
                self.check_ldap()
        return names

    def check_proxy(self):
        enabled = self.config.get("network.proxy.enabled", False)
        if type(enabled) is not bool:
            self.add("network.proxy.enabled", "error", "开关必须为 true 或 false。")
        elif not enabled:
            self.add("network.proxy", "skip", "应用代理已关闭，HTTP 客户端仍可能读取进程环境代理。")
        else:
            self.check_proxy_values()

    def check_proxy_values(self):
        prefix = "network.proxy"
        urls = [self.config.get(f"{prefix}.{part}", "") for part in ("http_proxy", "https_proxy")]
        credentials = [self.config.get(f"{prefix}.{part}", "") for part in ("proxy_username", "proxy_password")]
        if not any(urls) or any(url != "" and not valid_address(url, {"http", "https"}) for url in urls):
            self.add(prefix, "error", "启用代理时至少设置一个有效的 HTTP 或 HTTPS 代理 URL。")
        elif not all(isinstance(value, str) for value in credentials) or sum(map(nonempty, credentials)) == 1:
            self.add(prefix, "error", "代理用户名和密码必须同时设置，或同时留空。")
        else:
            self.add(prefix, "ok", "应用代理配置格式有效。")

    def check_local_paths(self, tls_dir):
        self.check_logging_paths()
        backend = self.config.get("cache.backend", "memory")
        if isinstance(backend, str) and backend.lower() == "file":
            cache_path = self.config.get("cache.file.location", "cache_files")
            if nonempty(cache_path):
                self.check_writable_directory("paths.cache", self.root / cache_path)

        if tls_dir is not None:
            self.check_https_certificate(tls_dir)

    def check_database(self, database):
        engine = database["ENGINE"]
        if engine == "django.db.backends.sqlite3":
            path = Path(database["NAME"])
            try:
                if (path.exists() or path.is_symlink()) and (not path.is_file() or not os.access(path, os.R_OK | os.W_OK)):
                    raise OSError
                if not path.parent.is_dir() or not os.access(path.parent, os.W_OK | os.X_OK):
                    raise OSError
            except (OSError, ValueError):
                self.add("database.sqlite", "error", "SQLite 文件或其上级目录不可访问。")
            else:
                self.add("database.sqlite", "ok", "SQLite 路径权限通过检查。")
        elif engine == "django.db.backends.postgresql":
            root_certificate = database.get("OPTIONS", {}).get("sslrootcert")
            if root_certificate:
                self.check_readable_path("control.database.sslrootcert", Path(root_certificate), directory=False)
            self.add("database.postgresql", "ok", "PostgreSQL 配置通过检查，数据库连接由部署验收核对。")

    def check_logging_paths(self):
        logging_path = self.environ.get("APP_LOGGING_CONFIG_FILE") or self.root / "conf/logging_config.yaml"
        logging_config = ConfigManager()
        try:
            logging_config.load_config(logging_path, self.environ)
        except (RecursionError, TypeError, ValueError, YAMLError):
            self.add("paths.logging_config", "error", "日志配置文件不存在、不可读或 YAML 语法无效。")
            return

        if logging_config.get("version") != 1:
            self.add("paths.logging_config", "error", "日志配置文件必须采用 version: 1 格式。")
            return
        self.add("paths.logging_config", "ok", "日志配置文件可读取，YAML 语法有效。")
        files = [
            handler["filename"] for handler in logging_config.get_dict("handlers").values()
            if isinstance(handler, dict) and "filename" in handler
        ]
        for index, file_path in enumerate(files, 1):
            check_id = f"paths.log_file.{index}"
            if not nonempty(file_path) or "\x00" in file_path:
                self.add(check_id, "error", "日志文件路径必须为非空字符串。")
                continue
            path = Path(file_path)
            try:
                file_writable = not (path.exists() or path.is_symlink()) or (
                    path.is_file() and os.access(path, os.W_OK)
                )
            except OSError:
                file_writable = False
            if not file_writable:
                self.add(check_id, "error", "当前运行用户无法访问或写入日志文件。")
            else:
                self.check_writable_directory(check_id, path.parent, must_exist=True)

    def check_https_certificate(self, directory):
        cert_name = self.environ.get("CERT_FILE_NAME") or "server.crt"
        key_name = self.environ.get("KEY_FILE_NAME") or "server.key"
        if any(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", name) is None for name in (cert_name, key_name)):
            self.add("https.certificate", "error", "代理证书和私钥只接受不含目录的文件名。")
            return
        cert_file = directory / cert_name
        key_file = directory / key_name
        try:
            if not (cert_file.is_file() and key_file.is_file()):
                raise OSError
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert_file, key_file, password="")
        except (OSError, ValueError):
            self.add("https.certificate", "error", "代理证书或私钥不可读、格式不受支持或无法配对。")
        else:
            self.add("https.certificate", "ok", "代理证书与私钥可读取并配对。")

    def check_writable_directory(self, check_id, path, must_exist=False):
        exists = False
        try:
            exists = path.exists() or path.is_symlink()
            parent = next((part for part in path.parents if part.exists() or part.is_symlink()), path)
            target = path if exists else parent
            writable = target.is_dir() and os.access(target, os.W_OK | os.X_OK)
        except (OSError, ValueError):
            writable = False

        if must_exist and not exists:
            self.add(check_id, "error", "日志文件的上级目录必须在应用启动前创建。")
        elif not writable:
            self.add(check_id, "error", "当前运行用户无法写入此目录或创建它。")
        elif not exists:
            self.add(check_id, "warning", "目录尚未创建，当前运行用户可写入现有上级目录。")
        else:
            self.add(check_id, "ok", "当前运行用户对目录有写入权限。")

    def check_readable_path(self, check_id, path, directory):
        try:
            if directory:
                readable = path.is_dir() and os.access(path, os.R_OK | os.X_OK)
            else:
                readable = path.is_file() and os.access(path, os.R_OK)
        except (OSError, ValueError):
            readable = False
        if readable:
            self.add(check_id, "ok", "当前运行用户可以读取。")
        else:
            self.add(check_id, "error", "路径不存在、类型不匹配或当前运行用户不可读。")

    def ldap_check_id(self, field):
        if self.config.has_realms:
            return f"realms.{self.config.current_realm()}.{field}"
        return field

    def add_ldap(self, field, status, message):
        self.add(self.ldap_check_id(field), status, message)

    def check_ldap(self):
        ldap_type = self.config.get("ldap.type", "ad")
        adapter = LDAPFactory.adapter_type(ldap_type)
        if adapter is None:
            self.add_ldap("ldap.type", "error", "请选择已安装的目录类型。")
            return
        tls_prefix = f"ldap.{ldap_type}.tls"
        self.check_ldap_connection_settings(ldap_type)
        if not LDAPFactory.supports('unlock', self.config):
            self.add_ldap("ldap.unlock", "warning", "当前目录未启用自助解锁。")
        for key, is_directory in LDAP_TLS_PATHS.items():
            field = f"{tls_prefix}.{key}"
            value = self.config.get(field, "")
            if value != "" and not isinstance(value, str):
                self.add_ldap(field, "error", "证书或密钥路径必须为字符串。")
            elif nonempty(value):
                path = self.root / value.strip()
                self.check_readable_path(self.ldap_check_id(field), path, directory=is_directory)

        cert = self.config.get(f"{tls_prefix}.local_certificate_file", "")
        key = self.config.get(f"{tls_prefix}.local_private_key_file", "")
        if nonempty(cert) != nonempty(key):
            self.add_ldap(tls_prefix, "error", "启用双向 TLS 时同时配置客户端证书与私钥。")

        if self.config.get("ldap.use_ssl", True) is not True:
            self.add_ldap("ldap.use_ssl", "error", "目录探测要求启用 LDAPS。")
        elif str(self.config.get(f"{tls_prefix}.validate", "required")).lower() != "required":
            self.add_ldap(f"{tls_prefix}.validate", "error", "目录探测要求证书校验模式为 required。")
        elif self.config.get(f"{tls_prefix}.validate_hostname", True) is not True:
            self.add_ldap(f"{tls_prefix}.validate_hostname", "error", "目录探测要求校验证书主机名。")
        else:
            self.add_ldap("ldap.tls", "ok", "已配置 LDAPS、证书验证和主机名校验。")

    def check_ldap_connection_settings(self, ldap_type):
        host = self.config.get("ldap.host")
        if not ldap_host_is_valid(host):
            self.add_ldap("ldap.host", "error", "LDAP 地址应为主机名或 IP，协议和端口请分别配置。")
        for field, default in (("ldap.port", 636), ("ldap.connection_timeout", 10), ("ldap.response_timeout", 30)):
            value = self.config.get(field, default)
            if type(value) is not int or not 1 <= value <= 65535:
                self.add_ldap(field, "error", "此项必须为 1 至 65535 之间的整数。")

        try:
            method = ldap_authentication_method(self.config, ldap_type=ldap_type)
        except ConfigurationError as error:
            self.add_ldap(error.field, "error", error.detail)
        else:
            if ldap_type == "ad":
                self.check_ad_channel_binding(method)
        for field in ("ldap.login_user", "ldap.login_password", "ldap.base_dn"):
            if not nonempty(self.config.get(field)):
                self.add_ldap(field, "error", "目录探测需要填写该字段。")

    def check_ad_channel_binding(self, method):
        try:
            mode = channel_binding.channel_binding_mode(self.config)
        except ValueError:
            self.add_ldap(NTLM_CHANNEL_BINDING_CHECK, "error", "ldap.ad.channel_binding 须为 auto、required 或 disabled。")
            return

        if method == "simple":
            if mode == "required":
                self.add_ldap(NTLM_CHANNEL_BINDING_CHECK, "error", "required 模式要求使用 AD NTLM 认证。")
            return

        if mode == "disabled":
            self.add_ldap(
                NTLM_CHANNEL_BINDING_CHECK, "warning",
                "配置已关闭 NTLM 通道绑定。若域控制器要求通道绑定，LDAPS 绑定可能失败。",
            )
            return

        try:
            enabled = channel_binding.channel_binding_enabled(self.config, authentication=method)
        except ValueError:
            enabled = False
        if enabled:
            status = "ok"
            message = (
                "当前 ldap3 支持 NTLM 通道绑定，AD NTLM 的 LDAPS 连接将启用通道绑定。"
                if mode == "auto" else
                "当前 ldap3 支持 NTLM 通道绑定，AD NTLM 的 LDAPS 连接已配置为要求通道绑定。"
            )
        else:
            status = "error" if mode == "required" else "warning"
            if channel_binding.channel_binding_supported():
                message = "启用 NTLM 通道绑定需要 LDAPS，以及服务器证书和主机名校验。"
            else:
                message = "当前 ldap3 不支持 NTLM 通道绑定。"
            if mode == "auto":
                message += "auto 模式将不启用通道绑定。"

        self.add_ldap(NTLM_CHANNEL_BINDING_CHECK, status, message + "域控制器是否强制要求通道绑定需另行核对。")

    def check_ldap_online(self):
        try:
            passed, role = probe_ldap(self.config)
        except Exception:
            # LDAP errors can include an account name, DN or server address.
            passed, role = False, None
        if not passed:
            self.add_ldap("ldap.online", "error", "LDAPS 绑定或 ldap.base_dn 读取失败，请核对网络、证书、凭据和搜索范围。")
            return

        if role == "replica":
            status, message = "warning", "服务账号已通过 LDAPS 绑定备用目录，ldap.base_dn 可读。"
        else:
            status, message = "ok", "服务账号已通过 LDAPS 绑定主目录，ldap.base_dn 可读。"
        if self.ldap_check_id(NTLM_CHANNEL_BINDING_CHECK) in self.results:
            message += "单次绑定结果无法判断域控制器是否强制要求通道绑定。"
        self.add_ldap("ldap.online", status, message)
