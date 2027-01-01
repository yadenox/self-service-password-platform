from django.utils.translation import gettext_lazy as _

from apps.control.integration_plugins import ConsoleIntegration, OfficeLink, Permission, TokenProbe
from utils.format_username import EMAIL_FIELDS, FIELD_ALIASES


integration = ConsoleIntegration(
    show_credentials=True,
    setup_groups=(
        (_('应用能力 · 网页应用'), (('home', _('应用首页地址及 PC 端首页地址')),), ''),
        (_('安全设置'), (('domain', _('JSAPI 安全域名')),), _('如启用服务器出口 IP 白名单，填写应用对钉钉 API 请求的实际出口 IP。')),
        (_('免登回调核对'), (('callback', _('应用回调 URL')),), _('钉钉客户端取得免登码后，由页面跳转到此地址。')),
    ),
    permissions=(
        Permission('token', _('调用企业 API 基础权限'), 'qyapi_base'),
        Permission('member', _('成员信息读权限'), 'qyapi_get_member'),
        Permission('email', _('邮箱等个人信息（当前映射需要）'), 'fieldEmail', frozenset(EMAIL_FIELDS)),
        Permission('mobile', _('企业员工手机号信息（当前映射需要）'), 'fieldMobile', frozenset(FIELD_ALIASES['mobile'])),
    ),
    instructions=(
        _('为企业内部应用开通查询用户详情 <code>/topapi/v2/user/get</code>。通讯录权限范围和应用可见范围均需覆盖适用员工。'),
        _('按目录映射核对接口返回字段。组织邮箱对应 <code>org_email</code> 或 <code>orgEmail</code>，员工标识对应 <code>userid</code>。'),
        _('发布版本后，从钉钉客户端工作台打开应用核对免登。'),
    ),
    admin_links=((_('打开钉钉开发者后台'), 'https://open.dingtalk.com/'),),
    token_probe=TokenProbe(
        method='GET', endpoint='https://oapi.dingtalk.com/gettoken',
        fields=(('appkey', 'app_key'), ('appsecret', 'app_secret')),
        code_field='errcode', token_field='access_token',
    ),
    office_link=OfficeLink(
        scope_fields=('corp_id', 'app_key', 'app_id'), client_scope_fields=('corp_id', 'app_id'),
        numeric_scope_fields=frozenset({'app_id'}),
        member_field='userid', secondary_id_field='unionid', external_account_field='external_userid',
    ),
)
