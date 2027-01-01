import re

from django.utils.translation import gettext_lazy as _

from apps.control.integration_plugins import ConsoleIntegration, OfficeLink, Permission, ProbeDiagnostic, TokenProbe
from utils.format_username import FIELD_ALIASES


integration = ConsoleIntegration(
    show_credentials=True,
    setup_groups=(
        (_('应用功能 · 网页应用'), (('home', _('移动端主页及桌面端主页')),), _('两端通过同一个入口发起 OAuth 网页授权。')),
        (_('安全设置'), (('callback', _('重定向 URL（必填）')), ('origin', _('H5 可信域名（仅 JSAPI 使用）'))),
         _('当前 OAuth 网页登录只需登记重定向 URL，「事件与回调」留空。使用 JSAPI 时，才将完整 HTTPS 来源填入 H5 可信域名。'
           '如启用 IP 白名单，填写应用访问飞书 API 的服务端出口 IP。')),
    ),
    permissions=(
        Permission('member', _('获取通讯录基本信息'), 'contact:contact.base:readonly'),
        Permission('status', _('获取用户受雇信息'), 'contact:user.employee:readonly'),
        Permission('email', _('获取用户邮箱信息（当前映射需要）'), 'contact:user.email:readonly',
                   frozenset(FIELD_ALIASES['email'])),
        Permission('mobile', _('获取用户手机号（当前映射需要）'), 'contact:user.phone:readonly',
                   frozenset(FIELD_ALIASES['mobile'])),
        Permission('user-id', _('获取用户 User ID（当前映射需要）'), 'contact:user.employee_id:readonly',
                   frozenset(FIELD_ALIASES['userid'])),
    ),
    instructions=(
        _('为企业自建应用开通上述应用身份权限。应用按 <code>open_id</code> 查询同一员工的通讯录状态。'),
        _('通讯录可见范围和发布范围都需覆盖适用员工。使用工号、企业邮箱等其他字段时，按接口的字段权限开通并核对返回值。'),
        _('发布版本后，从飞书工作台打开网页应用并完成 OAuth 授权。'),
    ),
    admin_links=(
        (_('打开飞书开发者后台'), 'https://open.feishu.cn/app'),
        (_('获取单个用户信息'), 'https://open.feishu.cn/document/server-docs/contact-v3/user/get'),
    ),
    token_probe=TokenProbe(
        method='POST', endpoint='https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
        fields=(('app_id', 'app_id'), ('app_secret', 'app_secret')),
        code_field='code', token_field='tenant_access_token',
        diagnostics=(ProbeDiagnostic(21001, _(
            '飞书按平台策略拒绝了应用令牌请求（21001）。请核对应用所属组织，并在飞书开发者后台查看请求日志。'
            '如需联系飞书支持，请提供请求时间和后台日志 ID。'
        )),),
    ),
    office_link=OfficeLink(
        scope_fields=('tenant_key', 'app_id'), client_scope_fields=('app_id',),
        member_field='open_id', secondary_id_field='union_id', member_pattern=re.compile(r'ou_[A-Za-z0-9_-]{1,125}'),
        authorization_profile='raw_data', authorization_scope_fields=('tenant_key',),
        alternate_identifiers=('user_id', 'employee_no'),
    ),
)
