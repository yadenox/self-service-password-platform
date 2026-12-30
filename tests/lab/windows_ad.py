import argparse
import json
import logging
import os
import re
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import yaml

from utils.ldap.ad_adapter import ADAdapter
from utils.ldap.adapter import ACCOUNT_NOT_LOCKED_MESSAGE
from utils.ldap.errors import LDAPErrorCode, LDAPException
from utils.ldap.security_validator import LDAPSecurityValidator


MODES = ("ntlm", "simple")
SAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "conf" / "config.yaml.example"
DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
ACCOUNT = r"[a-z0-9][a-z0-9._-]{0,19}"
SECRET_ENV = r"SSPP_AD_[A-Z0-9_]+"


class LabError(RuntimeError):
    pass


def fields(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() <= set(required) | set(optional):
        raise LabError("配置字段不完整或含有未声明字段，请核对复跑说明")
    return value


def matches(value, pattern, message, *, flags=0):
    if not isinstance(value, str) or not re.fullmatch(pattern, value, flags):
        raise LabError(message)
    return value


def dn_key(value):
    try:
        parts = ADAdapter._dn_key(value)
    except ValueError:
        raise LabError("DN 格式无效") from None
    if not parts or any(len(rdn) != 1 for rdn in parts):
        raise LabError("请使用由单值 RDN 组成的完整 DN")
    return parts


def below(dn, base):
    return len(dn) > len(base) and dn[-len(base):] == base


def ou_dn(value):
    parts = dn_key(value)
    for index, ((attr, _),) in enumerate(parts):
        if attr == "dc":
            domain = parts[index:]
            if index and len(domain) >= 2 and all(rdn[0][0] == "dc" for rdn in domain):
                return parts, domain
            break
        if attr != "ou":
            break
    raise LabError("请提供包含域组件的专用 OU DN")


def account(value, ou, *, target=False, locked=False):
    required = ["username", "dn"]
    optional = []
    if target:
        required.append("object_guid")
    if locked:
        optional.append("password_env")
    else:
        required.append("password_env")
    if target and not locked:
        optional.extend(("change_password_env", "reset_password_env"))
    data = dict(fields(value, required, optional))
    username = matches(data["username"], ACCOUNT, "账号名必须是单独的 sAMAccountName", flags=re.IGNORECASE)
    dn = dn_key(data["dn"])
    if dn[0][0][0] != "cn" or not below(dn, ou):
        raise LabError("账号 DN 超出指定 OU")
    if username.casefold() in {"administrator", "krbtgt", "guest"}:
        raise LabError("请使用专用普通账号")
    if target:
        try:
            guid = UUID(data["object_guid"])
        except (TypeError, ValueError, AttributeError):
            raise LabError("测试账号 GUID 格式无效") from None
        if not guid.int:
            raise LabError("测试账号 GUID 为空")
        data["object_guid"] = str(guid)
    for key in ("password_env", "change_password_env", "reset_password_env"):
        if key in data:
            matches(data[key], SECRET_ENV, "密码环境变量名须以 SSPP_AD_ 开头")
    return data


def load_config(path, mode):
    with path.open(encoding="utf-8-sig") as stream:
        data = json.load(stream)
    fields(data, ("host", "ca_file", "domain", "employee_ou", "service_ou", "delegated_group_dn", "service", mode),
           ("port", *set(MODES) - {mode}))
    matches(data["host"], rf"(?=.{{1,253}}\Z){DNS_LABEL}(?:\.{DNS_LABEL})+",
            "LDAPS 主机名必须是证书对应的 FQDN", flags=re.IGNORECASE)
    if re.fullmatch(r"[0-9.]+", data["host"]):
        raise LabError("LDAPS 主机名必须是证书对应的 FQDN")
    matches(data["domain"], r"[a-z0-9][a-z0-9-]{0,14}", "NetBIOS 域名无效", flags=re.IGNORECASE)
    port = data.setdefault("port", 636)
    if type(port) is not int or not 1 <= port <= 65535:
        raise LabError("LDAPS 端口无效")
    if not isinstance(data["ca_file"], str) or not data["ca_file"]:
        raise LabError("请指定 CA PEM 文件")
    ca = path.parent / data["ca_file"]
    if not ca.is_file():
        raise LabError("CA PEM 文件不存在")
    data["ca_file"] = str(ca.resolve())

    employees, domain = ou_dn(data["employee_ou"])
    services, service_domain = ou_dn(data["service_ou"])
    if domain != service_domain or employees == services or below(employees, services) or below(services, employees):
        raise LabError("员工和服务账号须位于同一个域内彼此独立的 OU")
    if not below(dn_key(data["delegated_group_dn"]), services):
        raise LabError("委派组须位于指定服务 OU")
    data["service"] = account(data["service"], services)

    targets = []
    for name in MODES:
        if name not in data:
            continue
        scope = fields(data[name], ("employee",), ("locked",))
        scope["employee"] = account(scope["employee"], employees, target=True)
        targets.append(scope["employee"])
        if "locked" in scope:
            scope["locked"] = account(scope["locked"], employees, target=True, locked=True)
            targets.append(scope["locked"])
    accounts = [data["service"], *targets]
    if (len({item["username"].casefold() for item in accounts}) != len(accounts)
            or len({dn_key(item["dn"]) for item in accounts}) != len(accounts)
            or len({item["object_guid"] for item in targets}) != len(targets)):
        raise LabError("服务账号、员工和锁定账号必须各自独立")
    return data


def secret(account, key):
    value = os.environ.get(account.get(key, ""))
    if not value:
        raise LabError(f"请设置所选账号的 {key} 和对应的环境变量")
    return value


def adapter_config(data, mode):
    with SAMPLE_CONFIG.open(encoding="utf-8") as stream:
        security = yaml.safe_load(stream)["ldap"]["security"]
    security.update(
        validate_permissions_on_startup=True, validation_mode="strict", require_recommended_group=True,
        recommended_groups=[{"dn": data["delegated_group_dn"]}],
    )
    security["dangerous_groups"].append({"name": "Domain Admins"})
    service = data["service"]
    return {
        "ldap.host": data["host"], "ldap.port": data["port"], "ldap.domain": data["domain"],
        "ldap.use_ssl": True, "ldap.base_dn": data["employee_ou"],
        "ldap.login_user": service["username"] if mode == "ntlm" else service["dn"],
        "ldap.login_password": secret(service, "password_env"),
        "ldap.security.service_account_base_dn": service["dn"], "ldap.security": security,
        "ldap.ad.authentication": mode, "ldap.ad.tls.validate": "required",
        "ldap.ad.tls.validate_hostname": True, "ldap.ad.tls.ca_certs_file": data["ca_file"],
        "ldap.connection_timeout": 7, "ldap.response_timeout": 10,
    }


def confirm(accepted, message):
    if not accepted:
        raise LabError(message)


def verify_identity(adapter, account):
    identity = adapter.resolve_identity(account["username"])
    confirm(dn_key(identity["dn"]) == dn_key(account["dn"]) and identity["stable_id"] == account["object_guid"],
            "目录对象与确认的 DN 和 GUID 不符")


def account_locked(adapter, username):
    ok, status = adapter.get_account_status(username)
    confirm(ok and status["exists"] and not (status["disabled"] or status["expired"] or status["password_expired"]),
            "账号必须启用且账号和密码均在有效期内")
    return status["locked"]


@contextmanager
def step(mode, name):
    print(f"{mode} RUN {name}", flush=True)
    try:
        yield
    except LDAPException as error:
        issue = "写入结果未知，须人工核对目录状态" if error.code == LDAPErrorCode.WRITE_RESULT_UNKNOWN else f"LDAP 错误码 {error.code}"
        raise LabError(f"{mode} FAIL {name}，{issue}") from None
    except LabError as error:
        raise LabError(f"{mode} FAIL {name}，{error}") from None
    print(f"{mode} PASS {name}", flush=True)


def run(data, mode, write):
    config = adapter_config(data, mode)
    employee = data[mode]["employee"]
    locked = data[mode].get("locked")
    username = employee["username"]
    current = secret(employee, "password_env")
    unlock_password = secret(locked, "password_env") if write and locked and "password_env" in locked else None
    if write:
        changed = secret(employee, "change_password_env")
        reset = secret(employee, "reset_password_env")
        confirm(len({current, changed, reset}) == 3, "当前密码、修改密码和重置密码必须互不相同")

    with ExitStack() as stack:
        with step(mode, "服务账号 LDAPS 绑定"):
            adapter = stack.enter_context(ADAdapter(config=config))
        with step(mode, "严格服务账号权限校验"):
            with patch("utils.ldap.security_validator.get_config", return_value=config):
                confirm(LDAPSecurityValidator(adapter).validate_service_account()[0], "严格校验拒绝该服务账号")
        with step(mode, "查找员工并确认 DN 和 GUID"):
            verify_identity(adapter, employee)
        with step(mode, "员工状态读回"):
            confirm(not account_locked(adapter, username), "员工账号已锁定")
        with step(mode, "员工当前密码绑定"):
            confirm(adapter.authenticate(username, current)[0], "绑定失败")

        if locked:
            with step(mode, "确认专用锁定账号身份和状态"):
                unlock_adapter = stack.enter_context(ADAdapter(config=config))
                verify_identity(unlock_adapter, locked)
                was_locked = account_locked(unlock_adapter, locked["username"])

        if not write:
            print(f"{mode} SKIP 改密、重置和解锁（未启用 --write）", flush=True)
            return

        with step(mode, "本人改密"):
            confirm(adapter.change_password(username, current, changed)[0], "目录未确认改密")
        with step(mode, "改密后新密码绑定及状态读回"):
            confirm(adapter.authenticate(username, changed)[0] and not account_locked(adapter, username), "改密后验证失败")
        with step(mode, "委派重置"):
            confirm(adapter.reset_password(username, reset)[0], "目录未确认重置")
        with step(mode, "重置后新密码绑定及状态读回"):
            confirm(adapter.authenticate(username, reset)[0] and not account_locked(adapter, username), "重置后验证失败")

        if not locked or not was_locked:
            print(f"{mode} SKIP 委派解锁（没有确认已锁定的专用账号）", flush=True)
            return
        with step(mode, "委派解锁及状态读回"):
            ok, message = unlock_adapter.unlock_account(locked["username"])
            confirm(ok and message != ACCOUNT_NOT_LOCKED_MESSAGE, "未发生实际解锁，请核对目录状态")
            confirm(not account_locked(unlock_adapter, locked["username"]), "目录仍报告已锁定")
        if unlock_password is not None:
            with step(mode, "解锁后当前密码绑定"):
                confirm(unlock_adapter.authenticate(locked["username"], unlock_password)[0], "绑定失败")


def main():
    parser = argparse.ArgumentParser(description="在专用 Windows AD 测试 OU 验证项目 LDAPS 适配器")
    parser.add_argument("--config", required=True, type=Path, help="引用密码环境变量的 JSON 文件")
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--write", action="store_true", help="对配置指定的测试对象执行改密、重置和解锁")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        run(load_config(args.config, args.mode), args.mode, args.write)
    except LabError as error:
        print(error, flush=True)
        return 1
    except (OSError, UnicodeError, json.JSONDecodeError):
        print("无法读取测试配置，请检查文件和 JSON 语法", flush=True)
        return 1
    except Exception:
        print("验收意外中止，请依据最后一步核对目录状态", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
