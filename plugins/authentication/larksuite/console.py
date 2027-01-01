from django.utils.translation import gettext_lazy as _

from apps.control.integration_plugins import ConsoleIntegration, Permission


integration = ConsoleIntegration(
    show_credentials=True,
    validation_labels=(('trust_user_id_mapping', _('确认 Lark User ID 与目录登录名一一对应')),),
    setup_groups=(
        (_('应用功能 · 网页应用'), (('home', _('应用主页')),),
         _('请将此链接登记为 Lark 网页应用的主页。员工需通过此入口发起 Lark 授权。')),
        (_('安全设置'), (('callback', _('重定向 URL（必填）')),),
         _('在 Lark 开发者后台登记完整的 HTTPS 回调地址，保留 entry 参数。')),
    ),
    permissions=(
        Permission('member', _('获取通讯录基本信息'), 'contact:contact.base:readonly'),
        Permission('status', _('获取用户受雇信息'), 'contact:user.employee:readonly'),
        Permission('user-id', _('获取用户 User ID'), 'contact:user.employee_id:readonly'),
    ),
)
