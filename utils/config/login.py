"""Presentation policy for the shared login page. Never grants permissions."""

from utils.config.config_manager import ConfigurationError


def login_fields():
    from utils.config.managed import ManagedField
    from utils.oauth import OAuthFactory

    group = '登录方式'
    providers = OAuthFactory.login_providers()
    choices = [('directory', '企业账号登录')]
    choices.extend((key, login.label) for key, login in providers.items())
    ids = {key for key, _ in choices}
    yield ManagedField('login.primary', '首选登录方式', 'choice', group, default='auto',
                       choices=(('auto', '自动选择'), *choices),
                       help_text='自动选择时优先展示企业单点登录。不可用的方式会自动跳过。')
    yield ManagedField('login.order', '其他方式的显示顺序', 'string_list', group, default=[],
                       validator=lambda items: len(set(items)) == len(items) and set(items) <= ids,
                       help_text='每行填写一个标识。未列出的方式按默认顺序排列。可选值为 ' +
                                 '、'.join(sorted(ids)) + '。本地管理员入口始终排在最后。')
    yield ManagedField('login.show_local_admin', '显示本地管理员登录入口', 'boolean', group, default=True,
                       help_text='关闭后仍可通过 /console/login/ 登录管理台。')
    for key, label in choices:
        yield ManagedField(f'login.labels.{key}', f'{label}按钮文字', group=group, default='', max_length=48,
                           help_text=f'留空使用「{label}」。')


def require_employee_login(available, field="auth.providers"):
    if not available:
        raise ConfigurationError(field, "请保留至少一种员工登录方式。")


def validate_login_transition(previous, candidate):
    # A deployment may reserve a realm with no login. Keep those realms dormant.
    from utils.config.realms import use_realm

    for name in candidate.realm_names():
        with use_realm(name, config=candidate):
            if not candidate.has_realms or previous.directory_login_enabled() or previous.enabled_providers():
                require_employee_login(candidate.directory_login_enabled() or candidate.enabled_providers(),
                                       f'realms.{name}.providers' if candidate.has_realms else 'auth.providers')


def validate_login(config):
    from utils.config.managed import _typed

    data = config.get('login', {})
    if not isinstance(data, dict) or not isinstance(data.get('labels', {}), dict):
        raise ConfigurationError('login', '登录设置和按钮文字须为映射。')
    if not data:
        return
    fields = {field.path: field for field in login_fields()}
    if data.keys() - {'primary', 'order', 'show_local_admin', 'labels'}:
        raise ConfigurationError('login', '登录设置中有未登记的选项。')
    values = {f'login.{key}': value for key, value in data.items() if key != 'labels'}
    values.update({f'login.labels.{key}': value for key, value in data.get('labels', {}).items()})
    for path, value in values.items():
        if path not in fields or not _typed(fields[path], value) or (
                fields[path].validator and not fields[path].validator(value)):
            raise ConfigurationError(path, '请核对登录方式标识、排列顺序或按钮文字。')


def oidc_console_scope(config):
    """Bind an opt-in at login to the current organization's OIDC identity configuration."""
    if ('oidc' not in config.enabled_providers()
            or config.get('oauth_providers.oidc.console_login', False) is not True):
        return None
    from utils.oauth import OAuthFactory

    login = OAuthFactory.login_for('oidc')
    if login is None:
        return None
    application = login.application(config, 'oidc')
    domains = config.get('oauth_providers.oidc.allowed_email_domains')
    if not (application.get('issuer') and application.get('client_id') and domains):
        return None
    return {'realm': config.current_realm(), 'application': application, 'domains': domains}
