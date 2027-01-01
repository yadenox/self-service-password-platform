from django.utils.translation import gettext

"""Present the LDAP client's live configuration without probing the directory."""

from utils.config.django_runtime import ldap_authentication_method
from utils.ldap import channel_binding


def ad_channel_binding_status(config):
    if config.get('ldap.type', 'ad') != 'ad':
        return None

    supported = channel_binding.channel_binding_supported()
    authentication = mode = None
    try:
        mode = channel_binding.channel_binding_mode(config)
        authentication = ldap_authentication_method(config, ldap_type='ad')
        active = channel_binding.channel_binding_enabled(config, authentication=authentication)
    except ValueError:
        status = gettext('配置待核对')
        if mode == 'required' and authentication == 'simple':
            detail = gettext('当前使用 SIMPLE 认证。将通道绑定设为 required 需要使用 AD NTLM。')
        elif mode == 'required' and authentication == 'ntlm' and not supported:
            detail = gettext('设为 required 时，运行进程需要支持通道绑定的 LDAP 客户端。')
        elif mode and authentication:
            detail = gettext('请核对 LDAPS、证书校验和主机名校验设置。')
        else:
            detail = gettext('请核对 AD 认证方式与通道绑定模式。')
    else:
        if authentication == 'simple':
            status, detail = gettext('不适用'), gettext('当前使用 SIMPLE 认证。此通道绑定选项用于 AD NTLM。')
        elif active:
            status, detail = gettext('将请求通道绑定'), gettext('应用按当前配置在 NTLM 绑定时请求通道绑定。')
        elif mode == 'disabled':
            status, detail = gettext('已禁用'), gettext('当前配置关闭了 NTLM 通道绑定。域控强制通道绑定时，NTLM 绑定可能失败。')
        elif not supported:
            status, detail = gettext('客户端能力不足'), gettext('运行进程的 LDAP 客户端缺少此能力。接入要求通道绑定的域控前，请核对客户端版本。')
        else:
            status, detail = gettext('连接条件未满足'), gettext('启用 NTLM 通道绑定需要经过证书和主机名校验的 LDAPS。')

    return {
        'authentication': authentication.upper() if authentication else '',
        'mode': mode,
        'supported': supported,
        'status': status,
        'detail': detail,
    }
