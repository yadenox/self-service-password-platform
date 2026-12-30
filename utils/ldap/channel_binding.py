"""Check whether ldap3 can use channel binding on verified AD LDAPS."""

from inspect import signature

import ldap3


def channel_binding_supported() -> bool:
    if getattr(ldap3, 'TLS_CHANNEL_BINDING', None) is None:
        return False
    try:
        return 'channel_binding' in signature(ldap3.Connection).parameters
    except (TypeError, ValueError):
        return False


def channel_binding_mode(config) -> str:
    value = config.get('ldap.ad.channel_binding', 'auto')
    mode = value.lower() if isinstance(value, str) else None
    if mode not in ('auto', 'required', 'disabled'):
        raise ValueError('ldap.ad.channel_binding 必须为 auto、required 或 disabled')
    return mode


def channel_binding_enabled(config, *, authentication) -> bool:
    mode = channel_binding_mode(config)
    if mode == 'disabled':
        return False

    host = config.get('ldap.host', '')
    plaintext_url = isinstance(host, str) and host.strip().lower().startswith(('ldap://', 'ldapi://'))
    ntlm = isinstance(authentication, str) and authentication.lower() == 'ntlm'
    if not ntlm or config.get('ldap.use_ssl', True) is not True or plaintext_url:
        if mode == 'required':
            raise ValueError('ldap.ad.channel_binding 为 required 时需要 AD NTLM 和 LDAPS')
        return False
    if not channel_binding_supported():
        if mode == 'required':
            raise ValueError('ldap.ad.channel_binding 为 required，但当前 ldap3 不支持 TLS 通道绑定')
        return False

    validation = config.get('ldap.ad.tls.validate', 'required')
    if (not isinstance(validation, str) or validation.lower() != 'required'
            or config.get('ldap.ad.tls.validate_hostname', True) is not True):
        if mode == 'required':
            raise ValueError('LDAP TLS 通道绑定需要验证服务器证书和主机名')
        return False
    return True
