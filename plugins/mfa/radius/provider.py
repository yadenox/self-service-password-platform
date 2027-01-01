"""Verify an employee OTP against the deployment's dedicated RADIUS endpoint."""

import asyncio
import logging
import re
from dataclasses import dataclass, field
from io import StringIO
from ipaddress import ip_address, ip_network

from utils.config.config_manager import ConfigurationError
from utils.mfa_otp import BaseOTPProvider


_PREFIX = 'mfa.radius'
_NETWORKS = tuple(ip_network(network) for network in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8'))
_ATTRIBUTES = '''
ATTRIBUTE User-Name 1 string
ATTRIBUTE User-Password 2 octets
ATTRIBUTE NAS-Identifier 32 string
'''


@dataclass(frozen=True)
class RadiusSettings:
    host: str
    port: int
    secret: str = field(repr=False)
    nas_identifier: str
    timeout_seconds: int


def validate_radius_config(config):
    section = config.get(_PREFIX, {})
    if not isinstance(section, dict):
        raise ConfigurationError(_PREFIX, '此项必须为映射')
    enabled = section.get('enabled', False)
    if type(enabled) is not bool:
        raise ConfigurationError(f'{_PREFIX}.enabled', '此项必须为布尔值')
    if not enabled:
        return None
    return _validate_settings(section)


def _validate_settings(section):
    host = section.get('host', '')
    if not isinstance(host, str):
        raise ConfigurationError(f'{_PREFIX}.host', '填写固定的 RFC 1918 私网 IPv4 或 IPv4 回环地址')
    try:
        address = ip_address(host)
    except ValueError:
        raise ConfigurationError(f'{_PREFIX}.host', '填写固定的 RFC 1918 私网 IPv4 或 IPv4 回环地址') from None
    if not any(address in network for network in _NETWORKS):
        raise ConfigurationError(f'{_PREFIX}.host', '填写固定的 RFC 1918 私网 IPv4 或 IPv4 回环地址')

    port = section.get('port', 1812)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ConfigurationError(f'{_PREFIX}.port', 'RADIUS 端口必须在 1 到 65535 之间')
    secret = section.get('secret', '')
    if not isinstance(secret, str) or not re.fullmatch(r'[!-~]{32,128}', secret):
        raise ConfigurationError(f'{_PREFIX}.secret', '填写 32 到 128 位不含空白的可打印 ASCII 共享密钥')
    nas_identifier = section.get('nas_identifier', 'sspp')
    if not isinstance(nas_identifier, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', nas_identifier):
        raise ConfigurationError(f'{_PREFIX}.nas_identifier', 'NAS 标识使用 1 到 64 位字母、数字、点、下划线或连字符')
    timeout = section.get('timeout_seconds', 3)
    if type(timeout) is not int or not 1 <= timeout <= 5:
        raise ConfigurationError(f'{_PREFIX}.timeout_seconds', 'RADIUS 超时必须在 1 到 5 秒之间')
    return RadiusSettings(str(address), port, secret, nas_identifier, timeout)


async def _exchange(settings, identity, otp):
    from pyrad.client_async import ClientAsync
    from pyrad.dictionary import Dictionary
    from pyrad.packet import AccessAccept

    # The library can log raw replies. Keep deployment diagnostics and audit at the factor boundary.
    protocol_logger = logging.getLogger('sspp.radius_protocol')
    protocol_logger.disabled = True
    client = ClientAsync(
        server=settings.host, auth_port=settings.port, secret=settings.secret.encode('ascii'),
        dict=Dictionary(StringIO(_ATTRIBUTES)), logger_name=protocol_logger.name,
        retries=0, timeout=settings.timeout_seconds, enforce_ma=True,
    )
    try:
        await client.initialize_transports(enable_auth=True)
        request = client.CreateAuthPacket(
            User_Name=identity, NAS_Identifier=settings.nas_identifier, message_authenticator=True,
        )
        request['User-Password'] = request.PwCrypt(otp)
        reply = await client.SendPacket(request)
        return reply.code == AccessAccept
    finally:
        await client.deinitialize_transports()


def _verify_otp(settings, *, realm, username, otp, has_realms):
    identity = f'{username}@{realm}' if has_realms else username
    if not username.isprintable() or ' ' in username or '@' in username or len(identity.encode('utf-8')) > 253:
        return False
    # Connect to one fixed peer and make one request within the configured deadline.
    async def verify():
        return await asyncio.wait_for(_exchange(settings, identity, otp), timeout=settings.timeout_seconds)

    return asyncio.run(verify())


def verify_radius_otp(config, realm, username, otp):
    settings = validate_radius_config(config)
    if settings is None:
        return False
    return _verify_otp(settings, realm=realm, username=username, otp=otp, has_realms=config.has_realms)


class RadiusOTPProvider(BaseOTPProvider):
    provider_type = 'radius'
    validate_config = staticmethod(_validate_settings)
    verify_otp = staticmethod(_verify_otp)
