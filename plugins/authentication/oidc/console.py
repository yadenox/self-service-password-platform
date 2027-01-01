from django.utils.translation import gettext_lazy as _

from apps.control.integration_plugins import ConsoleIntegration


integration = ConsoleIntegration(
    validation_labels=(
        ('ca_certs_file', _('OIDC CA 证书')),
        ('backchannel_origin', _('OIDC 后端 HTTPS 来源')),
        ('tenant_claim', _('租户声明及租户标识')),
        ('token_endpoint_auth_method', _('令牌端点的客户端认证方式')),
    ),
    instructions=(
        _('创建机密 Web 客户端，启用授权码流程、PKCE S256 和 RS256，登记完整回调 URL。'),
        _('允许已授权员工请求 <code>openid email</code>。身份提供商须返回已验证的企业邮箱，目录账号需使用相同的完整邮箱。'),
        _('在员工入口发起一次登录，确认回调成功并进入所选页面。'),
    ),
)
