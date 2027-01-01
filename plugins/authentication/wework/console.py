from django.utils.translation import gettext_lazy as _

from apps.control.integration_plugins import ConsoleIntegration, OfficeLink, Permission, TokenProbe
from utils.config.wework import WEWORK_PRIVATE_SCOPE, WEWORK_SILENT_SCOPE, wework_scope


_PRIVATE_INSTRUCTIONS = (
    _('私密授权由员工在客户端确认。应用通过 <code>/cgi-bin/auth/getuserdetail</code> 取得成员详情。'
      '按目录映射核对 <code>email</code>、<code>biz_mail</code> 或所选字段是否返回。'),
)

integration = ConsoleIntegration(
    show_credentials=True,
    validation_labels=(
        ('scope', _('网页授权模式')),
        ('oauth.user_identifier_mapping.wework', _('静默授权的目录身份映射')),
        ('trust_userid_mapping', _('目录 UserID 信任配置')),
    ),
    setup_groups=(
        (_('应用管理 · 自建应用'), (('home', _('应用主页')),), ''),
        (_('网页授权及 JS-SDK'), (('domain', _('可信域名')),), _('按后台提示完成域名归属验证。')),
        (_('企业可信 IP'), (), _('填写应用请求企业微信接口时使用的服务端出口 IP。')),
        (_('网页授权回调核对'), (('callback', _('授权回调 URL')),), _('确认回调使用已登记的可信域名。')),
    ),
    permissions=(Permission('scope', _('网页授权范围'), None),),
    instructions=(
        _('在自建应用的可见范围内加入适用员工，确认应用能通过 <code>/cgi-bin/user/get</code> 读取成员状态。'),
    ),
    admin_links=((_('打开企业微信管理后台'), 'https://work.weixin.qq.com/wework_admin/frame'),),
    scope_reader=wework_scope,
    scope_instructions=(
        (WEWORK_SILENT_SCOPE, (
            _('静默授权使用企业微信 UserID 匹配目录登录名。核对两端标识一一对应，目录映射保持 <code>userid</code> 且备用字段留空。'),
        )),
        (WEWORK_PRIVATE_SCOPE, _PRIVATE_INSTRUCTIONS),
        ('', _PRIVATE_INSTRUCTIONS),
    ),
    token_probe=TokenProbe(
        method='GET', endpoint='https://qyapi.weixin.qq.com/cgi-bin/gettoken',
        fields=(('corpid', 'corp_id'), ('corpsecret', 'agent_secret')),
        code_field='errcode', token_field='access_token',
    ),
    office_link=OfficeLink(
        scope_fields=('corp_id', 'agent_id'),
        client_scope_fields=('corp_id', 'agent_id'),
        numeric_scope_fields=frozenset({'agent_id'}),
        member_field='userid', secondary_id_field='open_userid',
        live_member_aliases=('UserId', 'user_id'), external_account_field='external_userid',
    ),
)
