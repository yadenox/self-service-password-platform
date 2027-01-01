"""Create and verify an initial production configuration in isolation."""

from collections.abc import Mapping
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from django import forms
from django.utils.translation import gettext, gettext_lazy
# Build and preflight can run before the bootstrap worker configures Django.
from django.utils.translation.trans_real import gettext_noop
from ldap3.core.exceptions import LDAPInvalidDnError
from ldap3.utils.dn import parse_dn
import yaml

from utils.config.authentication_schema import authentication_setup_fields
from utils.config.config_manager import ConfigurationError, ConfigManager
from utils.config.django_runtime import _directory_host, _public_origin, build_runtime_settings
from utils.config.ldap_scope import SCOPE_FIELDS, validate_ldap_scope
from utils.config.login import require_employee_login
from utils.config.realms import use_realm
from utils.config.schema_catalog import validate_field
from utils.config.sms_provider_contracts import sms_provider_extension, sms_provider_extensions, sms_setup_references
from utils.ldap.factory import LDAPFactory
from utils.ldap.security_validator import LDAPSecurityValidator
from utils.oauth import OAuthFactory


_EXAMPLE = Path(__file__).resolve().parents[2] / 'conf' / 'config.yaml.example'
_MAX_CONFIG_LENGTH = 65536
_METHODS = (
    ('email', gettext_lazy('邮箱')), ('sms', gettext_lazy('短信')), ('totp', gettext_lazy('身份验证器（TOTP）')),
    ('recovery_code', gettext_lazy('恢复码')), ('passkey', gettext_lazy('通行密钥（Passkey）')),
)
_REQUIRED_ENV = ('DJANGO_SECRET_KEY', 'LDAP_LOGIN_USER', 'LDAP_LOGIN_PASSWORD')
_DEPLOYMENT_ENV = {
    *_REQUIRED_ENV, 'HOME_URL', 'TRUST_PROXY_HEADERS', 'LDAP_CA_CERTS_FILE',
    'APP_REPLICAS', 'GUNICORN_WORKERS', 'REDIS_URL', 'SSPP_METRICS_TOKEN',
    'SSPP_DB_ENGINE', 'SSPP_DB_NAME', 'SSPP_DB_USER', 'SSPP_DB_PASSWORD',
    'SSPP_DB_HOST', 'SSPP_DB_PORT', 'SSPP_DB_SSLMODE', 'SSPP_DB_SSLROOTCERT',
    'SSPP_TOTP_FERNET_KEY',
    'SMTP_HOST', 'SMTP_PORT', 'SMTP_USER', 'SMTP_PASSWORD', 'SMTP_FROM_EMAIL',
    'SMTP_USE_TLS', 'SMTP_USE_SSL', 'SSPP_SMS_PROVIDER',
    'SSPP_RECOVERY_EMAIL_ATTRIBUTE', 'SSPP_RECOVERY_SMS_ATTRIBUTE',
}


class WizardError(ValueError):
    """A configuration generation error safe to display in the wizard."""

    def __init__(self, message, **params):
        self.message_id = message
        self.params = params
        super().__init__(message % params if params else message)

    def localized_message(self):
        message = gettext(self.message_id)
        return message % self.params if self.params else message


def _oauth_setup_contracts():
    for name, login in OAuthFactory.login_providers().items():
        fields = authentication_setup_fields(OAuthFactory.provider_class(name), login)
        if fields is not None:
            yield name, login.admin_label or login.label, fields


def _oauth_setup_choices():
    return tuple((name, label) for name, label, _fields in _oauth_setup_contracts())


def _localized_oauth_setup_choices():
    return [(name, gettext(str(label))) for name, label in _oauth_setup_choices()]


def deployment_environ(environ):
    """Keep only the agreed deployment settings for the bootstrap process."""
    if not isinstance(environ, Mapping):
        raise WizardError(gettext_noop('无法读取部署变量。'))
    sms_env = {name for provider, extension in sms_provider_extensions().items() if 'recovery' in extension.capabilities
               for name, _ in sms_setup_references(provider, extension).values()}
    oauth_env = {field.environment for _name, _label, fields in _oauth_setup_contracts() for field in fields}
    return {
        **{name: environ[name] for name in _DEPLOYMENT_ENV | sms_env | oauth_env if isinstance(environ.get(name), str)},
        'APP_ENV': 'production',
    }


def _text(values, field, *, required=True):
    value = values.get(field, '')
    if not isinstance(value, str) or len(value) > 2048 or '${' in value or any(ord(c) < 32 for c in value):
        raise WizardError(gettext_noop('向导字段包含无效字符。'))
    value = value.strip()
    if required and not value:
        raise WizardError(gettext_noop('请填写所有必填字段。'))
    return value


def _origin(value):
    class _Site:
        def get(self, field, default=''):
            return value

    try:
        if not value.lower().startswith('https://') or any(char in value for char in '?#\\'):
            raise ValueError
        origin = _public_origin(_Site(), production=True)
        _directory_host(urlsplit(origin).hostname)
        return origin
    except ValueError:
        raise WizardError(gettext_noop('请填写 HTTPS 来源，只包含主机名和可选端口。')) from None


def _dn(value):
    if value:
        try:
            parse_dn(value, strip=True)
        except LDAPInvalidDnError:
            raise WizardError(gettext_noop('请填写有效的完整 DN。')) from None
    return value


def _clean(check, value):
    try:
        return check(value)
    except WizardError as error:
        raise forms.ValidationError(error.localized_message()) from None


class SiteForm(forms.Form):
    home_url = forms.CharField(
        label=gettext_lazy('公开 HTTPS 地址'), max_length=253, widget=forms.URLInput,
        help_text=gettext_lazy('填写员工访问的地址，例如 https://password.example.com。'),
    )

    def clean_home_url(self):
        return _clean(_origin, self.cleaned_data['home_url'])


class DirectoryForm(forms.Form):
    ldap_type = forms.ChoiceField(label=gettext_lazy('目录类型'))
    host = forms.CharField(label=gettext_lazy('主目录主机名或 IP'), max_length=253, help_text=gettext_lazy('主机名须与 LDAPS 证书匹配。'))
    port = forms.IntegerField(label=gettext_lazy('LDAPS 端口'), min_value=1, max_value=65535, required=False, initial=636)
    base_dn = forms.CharField(label=gettext_lazy('员工查询范围（Base DN）'), max_length=2048)
    allowed_ous = forms.CharField(
        label=gettext_lazy('允许的员工 OU'), required=False, max_length=16384, widget=forms.Textarea(attrs={'rows': 3}),
        help_text=gettext_lazy('每行填写一个 Base DN 下的完整 OU DN。留空时使用员工 Base DN。'),
    )
    excluded_ous = forms.CharField(
        label=gettext_lazy('排除的员工 OU'), required=False, max_length=16384, widget=forms.Textarea(attrs={'rows': 3}),
        help_text=gettext_lazy('每行填写一个 Base DN 下的完整 OU DN。排除范围优先。'),
    )
    allowed_groups = forms.CharField(
        label=gettext_lazy('允许的员工组'), required=False, max_length=16384, widget=forms.Textarea(attrs={'rows': 3}),
        help_text=gettext_lazy('每行填写一个完整组 DN。员工须直接属于其中任一组，留空时不限组。'),
    )
    domain = forms.CharField(label=gettext_lazy('目录域名'), max_length=253, required=False)
    authentication = forms.ChoiceField(
        label=gettext_lazy('目录绑定方式'), required=False,
        choices=(('', gettext_lazy('按目录类型使用默认方式')), ('ntlm', 'NTLM'), ('simple', 'SIMPLE')),
    )
    groups_base_dn = forms.CharField(
        label=gettext_lazy('OpenLDAP 组查询范围（Base DN）'), max_length=2048, required=False,
        help_text=gettext_lazy('使用组条目反查成员时填写。留空时读取员工目录条目和服务账号条目的 memberOf。'),
        widget=forms.TextInput(attrs={'data-directory-types': 'openldap'}),
    )
    disable_policy = forms.ChoiceField(
        label=gettext_lazy('OpenLDAP 禁用状态'), required=False,
        choices=(('', gettext_lazy('请选择')), ('shadow_expire', gettext_lazy('账户过期（shadowExpire）')),
                 ('ns_account_lock', gettext_lazy('账户禁用（nsAccountLock）')), ('custom', gettext_lazy('自定义禁用属性'))),
        help_text=gettext_lazy('按目录实际生效的禁用规则选择。应用会拒绝为已禁用员工写入目录。'),
        widget=forms.Select(attrs={'data-directory-types': 'openldap'}),
    )
    disable_attribute = forms.CharField(label=gettext_lazy('自定义禁用属性'), max_length=64, required=False,
                                        widget=forms.TextInput(attrs={
                                            'data-directory-types': 'openldap', 'data-disable-policies': 'custom',
                                        }))
    disable_values = forms.CharField(label=gettext_lazy('自定义禁用值'), max_length=512, required=False,
                                    help_text=gettext_lazy('用逗号分隔；任一值匹配时判定账户已禁用。'),
                                    widget=forms.TextInput(attrs={
                                        'data-directory-types': 'openldap', 'data-disable-policies': 'custom',
                                    }))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        types = [(name, LDAPFactory.adapter_type(name)) for name in LDAPFactory.get_supported_types()]
        self.fields['ldap_type'].choices = [(name, gettext(str(adapter.label or name))) for name, adapter in types]
        self.fields['domain'].widget.attrs['data-directory-types'] = ' '.join(
            name for name, adapter in types if adapter.requires_domain
        )

    def clean(self):
        values = super().clean()
        if not self.errors:
            _clean(_directory_values, values)
            if values['ldap_type'] == 'openldap':
                _clean(_disable_rule, values)
        return values


class AuthenticationForm(forms.Form):
    directory_login = forms.BooleanField(label=gettext_lazy('允许员工用目录账号登录'), initial=True, required=False)
    providers = forms.MultipleChoiceField(
        label=gettext_lazy('外部认证入口'), choices=_localized_oauth_setup_choices,
        required=False, widget=forms.CheckboxSelectMultiple,
    )
    recovery_reset = forms.MultipleChoiceField(label=gettext_lazy('找回密码验证方式'), choices=_METHODS, required=False,
                                               widget=forms.CheckboxSelectMultiple)
    recovery_unlock = forms.MultipleChoiceField(label=gettext_lazy('解锁账号验证方式'), choices=_METHODS, required=False,
                                                widget=forms.CheckboxSelectMultiple)

    def clean(self):
        values = super().clean()
        if not self.errors:
            _clean(_authentication_values, values)
        return values


class AdministratorForm(forms.Form):
    username = forms.RegexField(r'^[\w.@+-]+\Z', label=gettext_lazy('首个管理员账号'), max_length=150)


STEP_FORMS = {
    'site': SiteForm, 'directory': DirectoryForm, 'authentication': AuthenticationForm,
    'administrator': AdministratorForm,
}


def _section(values, name):
    section = values.get(name)
    if not isinstance(section, Mapping):
        raise WizardError(gettext_noop('请完成向导中的必填步骤。'))
    return section


def _port(value, default):
    if value in (None, ''):
        return default
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,5}', value.strip()):
        value = int(value.strip())
    if type(value) is not int or not 1 <= value <= 65535:
        raise WizardError(gettext_noop('端口必须在 1 到 65535 之间。'))
    return value


def _directory_scope(values, base_dn, ldap_type):
    scope = values.get('scope', {})
    if not isinstance(scope, dict):
        raise WizardError(gettext_noop('请核对员工 OU 和允许组的范围。'))
    scope = scope.copy()
    for name in SCOPE_FIELDS:
        if name in values:
            submitted = values[name]
            if not isinstance(submitted, str) or len(submitted) > 16384:
                raise WizardError(gettext_noop('请逐行填写完整 DN。'))
            scope[name] = submitted.strip().splitlines()
        if isinstance(scope.get(name), list):
            scope[name] = [_text({'dn': item}, 'dn', required=False) for item in scope[name]]
    try:
        validate_ldap_scope(base_dn, scope, ldap_type=ldap_type)
    except ConfigurationError as error:
        raise WizardError(error.detail) from None
    return {name: items for name, items in scope.items() if items}


def _directory_values(values):
    kind = _text(values, 'ldap_type').lower()
    adapter = LDAPFactory.adapter_type(kind)
    if adapter is None:
        raise WizardError(gettext_noop('请选择目录类型。'))
    method = _text(values, 'authentication', required=False).lower() or adapter.authentication_methods[-1]
    if method not in adapter.authentication_methods:
        raise WizardError(gettext_noop('目录类型与绑定方式不匹配。'))
    try:
        host = _directory_host(_text(values, 'host'))
        domain = _directory_host(_text(values, 'domain')) if adapter.requires_domain else ''
    except ValueError:
        raise WizardError(gettext_noop('请核对主目录主机名和当前目录类型要求的域名。')) from None
    base_dn = _dn(_text(values, 'base_dn'))
    return {
        'type': kind, 'host': host, 'domain': domain, 'authentication': method,
        'port': _port(values.get('port'), 636), 'base_dn': base_dn, 'scope': _directory_scope(values, base_dn, kind),
        'groups_base_dn': _dn(_text(values, 'groups_base_dn', required=False)) if kind == 'openldap' else '',
    }


def _disable_rule(values):
    policy = _text(values, 'disable_policy', required=False)
    if policy == 'shadow_expire':
        return {'attribute': 'shadowExpire', 'mechanism': 'shadow', 'check': 'expire_date'}
    if policy == 'ns_account_lock':
        return {'attribute': 'nsAccountLock', 'mechanism': '389ds', 'check': 'value', 'disabled_values': ['true', '1']}
    if policy == 'custom':
        attribute = _text(values, 'disable_attribute')
        if not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9-]{0,63}', attribute):
            raise WizardError(gettext_noop('请填写有效的 LDAP 禁用属性名。'))
        matches = [part.strip() for part in _text(values, 'disable_values').split(',') if part.strip()]
        if not matches:
            raise WizardError(gettext_noop('请填写表示账号已禁用的目录属性值。'))
        return {'attribute': attribute, 'mechanism': 'custom', 'check': 'value', 'disabled_values': matches}
    raise WizardError(gettext_noop('请为 OpenLDAP 选择实际生效的账号禁用规则。'))


def _choice_list(values, field, choices):
    value = values.get(field, [])
    allowed = {key for key, _ in choices}
    if not isinstance(value, list) or any(not isinstance(item, str) or item not in allowed for item in value):
        raise WizardError(gettext_noop('请选择向导支持的认证和验证方式。'))
    if len(set(value)) != len(value):
        raise WizardError(gettext_noop('每个认证或验证方式只能选择一次。'))
    return value


def _authentication_values(values):
    directory_login = values.get('directory_login', True)
    providers = _choice_list(values, 'providers', _oauth_setup_choices())
    try:
        require_employee_login(type(directory_login) is bool and (directory_login or providers))
    except ConfigurationError as exc:
        raise WizardError(exc.detail) from None
    return (
        directory_login, providers, _choice_list(values, 'recovery_reset', _METHODS),
        _choice_list(values, 'recovery_unlock', _METHODS),
    )


def _reference(name, *, optional=False):
    return '${' + name + (':}' if optional else '}')


def _environment_flag(environ, name, default):
    value = environ.get(name, str(default)).strip().lower()
    if value in ('true', '1'):
        return True
    if value in ('false', '0'):
        return False
    raise WizardError(gettext_noop('请将 %(name)s 设为 true 或 false。'), name=name)


def _fill_database(raw, environ):
    engine = environ.get('SSPP_DB_ENGINE', '').strip().lower() or 'sqlite'
    if engine not in ('sqlite', 'postgresql'):
        raise WizardError(gettext_noop('SSPP_DB_ENGINE 仅支持 sqlite 或 postgresql。'))
    name = '/var/lib/sspp/control.sqlite3'
    supplied_name = environ.get('SSPP_DB_NAME', '').strip()
    if engine == 'sqlite' and supplied_name and not Path(supplied_name).is_absolute():
        raise WizardError(gettext_noop('SQLite 的 SSPP_DB_NAME 必须是数据库文件的绝对路径。'))
    if engine == 'postgresql' or supplied_name:
        name = _reference('SSPP_DB_NAME')
    database = {'engine': engine, 'name': name}
    if engine == 'postgresql':
        database.update({
            'user': _reference('SSPP_DB_USER'), 'password': _reference('SSPP_DB_PASSWORD'),
            'host': _reference('SSPP_DB_HOST'), 'port': _port(environ.get('SSPP_DB_PORT'), 5432),
            'sslmode': _reference('SSPP_DB_SSLMODE', optional=True),
            'sslrootcert': _reference('SSPP_DB_SSLROOTCERT', optional=True),
        })
    raw['control'].update(enabled=True, file_config=True, managed_config=False, database=database)


def _fill_providers(raw, providers, environ):
    contracts = {name: fields for name, _label, fields in _oauth_setup_contracts()}
    for name in providers:
        target = raw['oauth_providers'].setdefault(name, {})
        for binding in contracts[name]:
            if binding.required or binding.write_when_unset or environ.get(binding.environment):
                _set_setup_field(target, binding.path, _oauth_setup_value(binding, environ))


def _set_setup_field(target, path, value):
    *parents, leaf = path.split('.')
    for key in parents:
        target = target.setdefault(key, {})
    target[leaf] = value


def _oauth_setup_value(binding, environ):
    field, var = binding.field, binding.environment
    if binding.kind in ('string_list', 'choices'):
        values = [part.strip() for part in environ.get(var, '').split(',') if part.strip()]
        if binding.lowercase:
            values = [value.lower() for value in values]
        if values and (any('${' in value for value in values) or field is not None and not validate_field(field, values)):
            raise WizardError(gettext_noop('请检查 %(variable)s 的取值范围。'), variable=var)
        return values
    if binding.kind == 'boolean' and binding.write_when_unset:
        value = _environment_flag(environ, var, field.default)
        if not validate_field(field, value):
            raise WizardError(gettext_noop('请检查 %(variable)s 的取值范围。'), variable=var)
        return value
    if binding.kind in ('integer', 'boolean'):
        return _scalar_setup_value(field, var, environ)
    return _reference(var, optional=not binding.required)


def _scalar_setup_value(field, var, environ):
    # Environment expansion always yields text. Only materialize declared public scalars.
    if field is None or field.secret or field.kind in ('text', 'textarea', 'choice'):
        return _reference(var)
    if field.kind not in ('integer', 'boolean'):
        raise WizardError(gettext_noop('请在部署 YAML 中填写复杂配置项 %(path)s。'), path=field.path)
    raw = environ.get(var, '').strip()
    if not raw:
        raise WizardError(gettext_noop('请填写 %(variable)s。'), variable=var)
    if field.kind == 'boolean':
        value = _environment_flag(environ, var, False)
    else:
        try:
            value = int(raw, 10)
        except ValueError:
            raise WizardError(gettext_noop('请将 %(variable)s 设为整数。'), variable=var) from None
    if not validate_field(field, value):
        raise WizardError(gettext_noop('请检查 %(variable)s 的取值范围。'), variable=var)
    return value


def _fill_recovery(raw, reset, unlock, environ):
    raw['recovery'].update(reset=reset, unlock=unlock)
    methods = set(reset) | set(unlock)
    if 'totp' in methods:
        raw.setdefault('mfa', {}).setdefault('totp', {})['fernet_key'] = _reference('SSPP_TOTP_FERNET_KEY')
    if 'email' in methods:
        raw['recovery']['directory']['email_attribute'] = _reference('SSPP_RECOVERY_EMAIL_ATTRIBUTE')
        use_ssl = _environment_flag(environ, 'SMTP_USE_SSL', False)
        use_tls = _environment_flag(environ, 'SMTP_USE_TLS', not use_ssl)
        raw['notifications']['email'].update(
            host=_reference('SMTP_HOST'), port=_port(environ.get('SMTP_PORT'), 465 if use_ssl else 587 if use_tls else 25),
            host_user=_reference('SMTP_USER', optional=True), host_password=_reference('SMTP_PASSWORD', optional=True),
            from_email=_reference('SMTP_FROM_EMAIL'), use_tls=use_tls, use_ssl=use_ssl,
        )
    if 'sms' in methods:
        raw['recovery']['directory']['sms_attribute'] = _reference('SSPP_RECOVERY_SMS_ATTRIBUTE')
        provider = environ.get('SSPP_SMS_PROVIDER', '').strip().lower()
        extension = sms_provider_extension(provider, 'recovery')
        if extension is None:
            raise WizardError(gettext_noop('请用 SSPP_SMS_PROVIDER 选择支持短信找回的已安装服务商。'))
        raw['sms']['provider'] = provider
        service = raw['sms'].setdefault(provider, {})
        fields = {item.path: item for item in extension.fields}
        for field, (var, optional) in sms_setup_references(provider, extension).items():
            if not optional or environ.get(var):
                _set_setup_field(service, field, _scalar_setup_value(fields.get(field), var, environ))


def build_config(values, environ):
    """Export the supported initial settings with deployment credentials left as references."""
    if not isinstance(values, Mapping):
        raise WizardError(gettext_noop('请先完成向导。'))
    environ = deployment_environ(environ)
    origin = _origin(_text(_section(values, 'site'), 'home_url'))
    if environ.get('HOME_URL') and _origin(_text(environ, 'HOME_URL')) != origin:
        raise WizardError(gettext_noop('向导填写的公开地址必须与部署变量 HOME_URL 一致。'))
    directory_form = _section(values, 'directory')
    directory = _directory_values(directory_form)
    directory_login, providers, reset, unlock = _authentication_values(_section(values, 'authentication'))

    with _EXAMPLE.open(encoding='utf-8') as stream:
        raw = yaml.safe_load(stream)
    raw['oauth']['home_url'] = origin
    raw['auth'].update(directory_login=directory_login, providers=providers)
    raw['auth'].pop('provider', None)
    _fill_providers(raw, providers, environ)
    method = directory.pop('authentication')
    scope = directory.pop('scope')
    ldap = raw['ldap']
    ldap.update(directory, login_user=_reference('LDAP_LOGIN_USER'), login_password=_reference('LDAP_LOGIN_PASSWORD'))
    if scope:
        ldap['scope'] = scope
    active = ldap.setdefault(ldap['type'], {})
    active['authentication'] = method
    active.setdefault('tls', {}).update(validate='required', validate_hostname=True,
                                        ca_certs_file=_reference('LDAP_CA_CERTS_FILE', optional=True))
    username = active.get('attributes', {}).get('username')
    if username:
        ldap['search_attributes'] = [username, 'mail', 'cn', 'displayName']
    else:
        ldap.pop('search_attributes', None)
    if ldap['type'] == 'openldap':
        state = active['account_status']
        state['disable_detection'] = [_disable_rule(directory_form)]
        state.pop('disabled', None)
        state.pop('disabled_attribute', None)
        active['memberof_overlay'] = not ldap['groups_base_dn']
    security = ldap['security']
    security['dangerous_groups'] = [
        'Domain Admins', 'Enterprise Admins', 'Schema Admins', 'Administrators',
        {'pattern': '(?i)^cn=.*admin.*,cn=users,'}, 'admin', 'wheel', 'root',
    ]
    security['system_admins']['exact_matches'] = ['Administrator']
    security['recommended_groups'] = []
    if environ.get('REDIS_URL', '').strip():
        raw['cache']['backend'] = 'redis'
    _fill_database(raw, environ)
    _fill_recovery(raw, reset, unlock, environ)
    payload = yaml.safe_dump(raw, allow_unicode=True, sort_keys=False)
    if len(payload) > _MAX_CONFIG_LENGTH:
        raise WizardError(gettext_noop('生成的配置超过安装向导的大小限制。'))
    return payload


def _canonical_yaml(config_yaml, environ):
    if not isinstance(config_yaml, str) or len(config_yaml) > _MAX_CONFIG_LENGTH:
        raise WizardError(gettext_noop('请使用向导生成的配置。'))
    if any(isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken)) for token in yaml.scan(config_yaml)):
        raise WizardError(gettext_noop('请使用向导生成的配置。'))
    raw = yaml.safe_load(config_yaml)
    ldap = raw['ldap']
    directory = {**ldap, 'ldap_type': ldap['type'], 'authentication': ldap[ldap['type']]['authentication']}
    if ldap['type'] == 'openldap':
        rule, = ldap['openldap']['account_status']['disable_detection']
        directory['disable_policy'] = {'shadow': 'shadow_expire', '389ds': 'ns_account_lock', 'custom': 'custom'}[rule['mechanism']]
        if directory['disable_policy'] == 'custom':
            directory.update(disable_attribute=rule['attribute'], disable_values=','.join(rule['disabled_values']))
    values = {
        'site': {'home_url': raw['oauth']['home_url']},
        'directory': directory,
        'authentication': {
            **raw['auth'], 'recovery_reset': raw['recovery']['reset'], 'recovery_unlock': raw['recovery']['unlock'],
        },
    }
    expected = build_config(values, environ)
    if config_yaml != expected:
        raise WizardError(gettext_noop('配置与向导生成的版本不一致，请重新生成。'))
    return expected


def _result(name, ok, message, **params):
    if not params:
        return {'name': name, 'ok': ok, 'message': message}
    display_params = {key: '、'.join(value) if isinstance(value, list) else value for key, value in params.items()}
    return {
        'name': name, 'ok': ok, 'message': message % display_params,
        'message_id': message, 'message_params': params,
    }


def _missing_openldap_attributes(adapter, config):
    schema = adapter.conn.server.schema
    if schema is None:
        raise WizardError(gettext_noop('无法读取 OpenLDAP schema。'))
    required = {adapter.username_attr, adapter.stable_id_attr, *adapter.state_attributes, *adapter.search_attributes}
    if adapter.ppolicy_enabled:
        required.update(adapter.expiry_attributes)
    if adapter.use_member_of:
        required.add(adapter.member_of_attr)
    for channel in ('email', 'sms'):
        attribute = config.get(f'recovery.directory.{channel}_attribute')
        if attribute:
            required.add(attribute)
    return sorted(name for name in required if name not in schema.attribute_types)


def preflight(config_yaml, environ):
    """Validate production settings and use the main LDAPS endpoint for read-only checks."""
    try:
        environ = deployment_environ(environ)
        config_yaml = _canonical_yaml(config_yaml, environ)
        required = list(_REQUIRED_ENV)
        if environ.get('SSPP_DB_ENGINE', '').strip().lower() == 'postgresql':
            required.extend(('SSPP_DB_NAME', 'SSPP_DB_USER', 'SSPP_DB_PASSWORD', 'SSPP_DB_HOST'))
        missing = [key for key in required if not environ.get(key, '').strip()]
        if missing:
            return [_result(
                gettext_noop('生产配置'), False, gettext_noop('请设置部署变量 %(variables)s。'), variables=missing,
            )]
        config = ConfigManager()
        with TemporaryDirectory(prefix='sspp-setup-check-') as directory:
            path = Path(directory) / 'config.yaml'
            path.write_text(config_yaml, encoding='utf-8')
            config.load_config(path, environ)
        with use_realm('default', config=config):
            config.validate()
            build_runtime_settings(config, environ)
            if config.get('ldap.type') == 'openldap':
                _dn(config.get('ldap.login_user'))
    except ConfigurationError as error:
        return [_result(
            gettext_noop('生产配置'), False, gettext_noop('请核对配置项 %(field)s 及其对应的部署变量。'), field=error.field,
        )]
    except (WizardError, OSError, yaml.YAMLError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return [_result(gettext_noop('生产配置'), False, gettext_noop('请核对向导设置和部署变量，再重新生成配置。'))]

    checks = [_result(gettext_noop('生产配置'), True, gettext_noop('已通过生产配置校验。'))]
    try:
        with use_realm('default', config=config):
            openldap = config.get('ldap.type') == 'openldap'
            adapter = LDAPFactory.create_adapter(read_only=True, config=config)
            adapter.connection_timeout = min(adapter.connection_timeout, 10)
            adapter.response_timeout = min(adapter.response_timeout, 10)
            adapter.read_server_info = openldap
            with adapter:
                if adapter.connection_info()['role'] != 'primary' or not adapter.probe_base():
                    return checks + [_result(
                        gettext_noop('主目录 LDAPS'), False, gettext_noop('无法从主目录读取员工查询基准条目。'),
                    )]
                checks.append(_result(gettext_noop('主目录 LDAPS'), True, gettext_noop('已验证服务器证书、服务账号绑定和员工查询范围。')))
                if openldap:
                    missing = _missing_openldap_attributes(adapter, config)
                    if missing:
                        return checks + [_result(
                            gettext_noop('OpenLDAP 属性'), False, gettext_noop('目录 schema 缺少属性 %(attributes)s。'),
                            attributes=missing,
                        )]
                    checks.append(_result(gettext_noop('OpenLDAP 属性'), True, gettext_noop('目录 schema 包含员工查询和账号状态所需的属性。')))
                passed, _ = LDAPSecurityValidator(adapter, config=config).validate_service_account()
                checks.append(_result(
                    gettext_noop('目录服务账号'), passed,
                    gettext_noop('已通过服务账号安全检查。') if passed else gettext_noop('服务账号未通过安全检查，请核对账号和组成员权限。'),
                ))
    except WizardError:
        checks.append(_result(gettext_noop('OpenLDAP 属性'), False, gettext_noop('无法读取目录 schema，请检查服务账号的读取权限。')))
    except Exception:
        checks.append(_result(gettext_noop('主目录预检'), False, gettext_noop('请检查 LDAPS 连接、服务器证书及服务账号的读取权限。')))
    return checks
