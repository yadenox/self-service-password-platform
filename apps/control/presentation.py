"""Translate built-in console labels without treating configuration values as messages."""

from django.utils.translation import gettext, gettext_lazy

from utils.config import provider_locale
from utils.config.schema_i18n import field_declaration, schema_field_text, schema_text
from utils.config.schema_manifest import canonical_field_path, module_metadata

from .config_text import builtin_field


_GROUP_COMPONENTS = {
    '默认目录': 'default-directory',
    '站点与品牌': 'branding-site',
    '站点地址与回调': 'public-origin',
    '会话与限流': 'session',
    '连接设置': 'directory-connection',
    '认证入口': 'auth-entries',
    '账号找回': 'recovery',
    '密码策略': 'password-policy',
    '登录方式': 'login',
    '审批': 'approvals',
    '审批通知': 'approval-notices',
    '通知开关与提醒': 'notifications',
    '通知文案': 'notification-templates',
    '短信服务': 'sms',
    '短信验证参数': 'sms-verification',
    '邮件与 SMTP': 'smtp',
    '到期提醒': 'expiry',
    '办公消息': 'office-messages',
    '品牌': 'branding',
}
_CHECK_MESSAGES = {
    '无法核对配置版本的完整性和签名密钥。': gettext_lazy('无法核对配置版本的完整性和签名密钥。'),
    '目标版本不再接收此配置项。': gettext_lazy('目标版本不再接收此配置项。'),
    '凭据的使用目标与发布时不一致。': gettext_lazy('凭据的使用目标与发布时不一致。'),
    '配置无法通过目标版本的校验。': gettext_lazy('配置无法通过目标版本的校验。'),
    '当前版本已不接收此字段的托管覆盖。': gettext_lazy('当前版本已不接收此字段的托管覆盖。'),
    '草稿中的配置不符合当前字段的类型或取值要求。': gettext_lazy('草稿中的配置不符合当前字段的类型或取值要求。'),
    '凭据的使用目标与保存草稿时不一致。': gettext_lazy('凭据的使用目标与保存草稿时不一致。'),
    '无法验证此草稿的完整性。': gettext_lazy('无法验证此草稿的完整性。'),
    '草稿无法通过当前配置校验。': gettext_lazy('草稿无法通过当前配置校验。'),
}
_ERROR_MESSAGES = {
    '激活码无效或已过期。': gettext_lazy('激活码无效或已过期。'),
    '请先验证激活码。': gettext_lazy('请先验证激活码。'),
    '绑定请求已失效，请重新登录。': gettext_lazy('绑定请求已失效，请重新登录。'),
    '动态口令验证未通过。': gettext_lazy('动态口令验证未通过。'),
    '请选择有效的目录域。': gettext_lazy('请选择有效的目录域。'),
    '请选择目录用户或目录组。': gettext_lazy('请选择目录用户或目录组。'),
    '请由其他系统管理员调整你的角色。': gettext_lazy('请由其他系统管理员调整你的角色。'),
    '此授权已变更，请重新核对列表。': gettext_lazy('此授权已变更，请重新核对列表。'),
    '此授权已撤回，请重新核对列表。': gettext_lazy('此授权已撤回，请重新核对列表。'),
    '请先启用控制台多因素验证。': gettext_lazy('请先启用控制台多因素验证。'),
    '目录账号已变更，请重新核对。': gettext_lazy('目录账号已变更，请重新核对。'),
    '此目录账号没有可用的控制台授权。': gettext_lazy('此目录账号没有可用的控制台授权。'),
    '此账号尚未绑定验证器，请签发首次登录激活码。': gettext_lazy('此账号尚未绑定验证器，请签发首次登录激活码。'),
    '找不到已登记且仍获授权的目录管理员。': gettext_lazy('找不到已登记且仍获授权的目录管理员。'),
    '角色或目录域无效。': gettext_lazy('角色或目录域无效。'),
    '请提供有效的目录用户或组。': gettext_lazy('请提供有效的目录用户或组。'),
    '无法确认目录用户或组的稳定身份。': gettext_lazy('无法确认目录用户或组的稳定身份。'),
    '目录对象已变化，请重新查询后确认授权。': gettext_lazy('目录对象已变化，请重新查询后确认授权。'),
    '不能清空配置文件。': gettext_lazy('不能清空配置文件。'),
    '请检查配置类型、字段及文件路径。': gettext_lazy('请检查配置类型、字段及文件路径。'),
    '关闭管理台会失去文件回档入口，请从部署端执行。': gettext_lazy('关闭管理台会失去文件回档入口，请从部署端执行。'),
    '请提交不带 YAML 指令的配置文档。': gettext_lazy('请提交不带 YAML 指令的配置文档。'),
    'YAML 中请直接填写值。锚点和别名不可用。': gettext_lazy('YAML 中请直接填写值。锚点和别名不可用。'),
    'YAML 结构超出限制，请缩小编辑范围。': gettext_lazy('YAML 结构超出限制，请缩小编辑范围。'),
    'YAML 中请使用常规文本、数字、布尔值、列表和映射。': gettext_lazy('YAML 中请使用常规文本、数字、布尔值、列表和映射。'),
    'YAML 映射键必须为文本。': gettext_lazy('YAML 映射键必须为文本。'),
    'YAML 数值必须为有限值。': gettext_lazy('YAML 数值必须为有限值。'),
    'YAML 内容超出大小限制。': gettext_lazy('YAML 内容超出大小限制。'),
    '请提交单个顶层为映射的 YAML 文档。': gettext_lazy('请提交单个顶层为映射的 YAML 文档。'),
    'YAML 文档格式无效，请检查语法和数据类型。': gettext_lazy('YAML 文档格式无效，请检查语法和数据类型。'),
    'YAML 包含此范围之外或不支持在 YAML 中编辑的字段。': gettext_lazy('YAML 包含此范围之外或不支持在 YAML 中编辑的字段。'),
}


def provider_label(provider, label, *, kind='oauth'):
    if kind != 'office':
        return provider_locale.authentication_label(provider, label)
    module = f'notifications.office.{provider}'
    metadata = module_metadata(module)
    if metadata and metadata['id'] == module:
        key = metadata['labelKey']
        if label == schema_text(module, key, language='zh-hans'):
            return schema_text(module, key) or label
    return label


def _group_component(component):
    return schema_text('common', f'group.{_GROUP_COMPONENTS[component]}') or gettext(component)


def group_label(item):
    original = item['module_label']
    path = item['path']
    if item['category'] == 'extensions' or not builtin_field(path):
        return provider_locale.group_label(item) or original
    realm = item['realm']
    realm_caption = None
    if realm:
        template = schema_text('common', 'ui.realm_group') or gettext('目录域 %(realm)s').replace('%(realm)s', '{realm}')
        realm_caption = template.replace('{realm}', realm)
    declaration = field_declaration(path)
    if declaration is not None and (source := declaration[2].get('group')):
        if label := schema_field_text(path, 'group'):
            if original == source:
                return label
            if realm and source.startswith('默认目录 · ') and original == (
                f'目录域 {realm} · {source.removeprefix("默认目录 · ")}'
            ):
                _, separator, component = label.partition(' · ')
                if separator:
                    return f'{realm_caption}{separator}{component}'
    channel_group, separator, channel = original.partition(' · ')
    if separator and channel_group == '办公消息':
        section = canonical_field_path(path).split('.')
        if section[:2] == ['notifications', 'office'] and len(section) >= 3:
            provider = section[2]
            suffix = f' ({provider})'
            if channel.endswith(suffix):
                channel = provider_label(provider, channel.removesuffix(suffix), kind='office') + suffix
        return f'{_group_component(channel_group)}{separator}{channel}'
    parts = original.split(' · ')
    if not all(part in _GROUP_COMPONENTS or (realm and part == f'目录域 {realm}') for part in parts):
        return provider_locale.group_label(item) or original
    return ' · '.join(
        realm_caption if realm and part == f'目录域 {realm}' else _group_component(part)
        for part in parts
    )


def configuration_checks(checks):
    return [{**check, 'message': str(_CHECK_MESSAGES.get(check['message'], check['message']))} for check in checks]


def error_message(error):
    message = str(error)
    return str(_ERROR_MESSAGES.get(message, message))
