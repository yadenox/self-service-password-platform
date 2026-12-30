from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.http.request import split_domain_port
from django.shortcuts import render
from django.urls import NoReverseMatch, reverse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_POST
from redis.exceptions import RedisError

from apps.password_manager.oauth_entry import callback_changes, callback_urls
from utils.audit_logger import AuditPersistenceError
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.django_runtime import _validate_oauth
from utils.config.managed import describe_managed_fields
from utils.config.managed_identity import provider_registered
from utils.config.managed_runtime import get_yaml_baseline
from utils.config.realms import use_realm
from utils.config.wework import WEWORK_SILENT_SCOPE, wework_scope
from utils.format_username import EMAIL_FIELDS, FIELD_ALIASES
from utils.oauth import OAuthFactory

from .config_views import _settings_url
from .permissions import console_access
from .views import _admin_audit, _credential_attempt_allowed


_OTHER_FIELDS = {
    'scope': '网页授权模式',
    'ca_certs_file': 'OIDC CA 证书',
    'backchannel_origin': 'OIDC 后端 HTTPS 来源',
    'tenant_claim': '租户声明及租户标识',
    'token_endpoint_auth_method': '令牌端点的客户端认证方式',
    'oauth.user_identifier_mapping.wework': '静默授权的目录身份映射',
    'trust_userid_mapping': '目录 UserID 信任配置',
}
_ENTRY_LINKS = (
    ('应用主页', 'serviceCenter'),
    ('重置密码菜单', 'resetPassword'),
    ('解锁账号菜单', 'unlockAccount'),
    ('安全中心菜单', 'security'),
)
_TOKEN_PROVIDERS = frozenset({'wework', 'ding', 'feishu'})
_OFFICE_SETUP = {
    'wework': (
        ('应用管理 · 自建应用', (('home', '应用主页'),), ''),
        ('网页授权及 JS-SDK', (('domain', '可信域名'),), '按后台提示完成域名归属验证。'),
        ('企业可信 IP', (), '填写应用请求企业微信接口时使用的服务端出口 IP。'),
        ('网页授权回调核对', (('callback', '授权回调 URL'),), '确认回调使用已登记的可信域名。'),
    ),
    'ding': (
        ('应用能力 · 网页应用', (('home', '应用首页地址及 PC 端首页地址'),), ''),
        ('安全设置', (('domain', 'JSAPI 安全域名'),), '如启用服务器出口 IP 白名单，填写应用对钉钉 API 请求的实际出口 IP。'),
        ('免登回调核对', (('callback', '应用回调 URL'),), '钉钉客户端取得免登码后，由页面跳转到此地址。'),
    ),
    'feishu': (
        ('应用功能 · 网页应用', (('home', '移动端主页及桌面端主页'),), '两端通过同一个入口发起 OAuth 网页授权。'),
        ('安全设置', (('callback', '重定向 URL（必填）'), ('origin', 'H5 可信域名（仅 JSAPI 使用）')),
         '当前 OAuth 网页登录只需登记重定向 URL，「事件与回调」留空。使用 JSAPI 时，才将完整 HTTPS 来源填入 H5 可信域名。'
         '如启用 IP 白名单，填写应用访问飞书 API 的服务端出口 IP。'),
    ),
}
_CHECK_UNAVAILABLE = '暂时无法完成应用令牌检测，请稍后重试。'
_FEISHU_POLICY_DENIED = (
    '飞书按平台策略拒绝了应用令牌请求（21001）。请核对应用所属组织，并在飞书开发者后台查看请求日志。'
    '如需联系飞书支持，请提供请求时间和后台日志 ID。'
)


def _site_origin():
    # PUBLIC_ORIGIN is derived at startup from oauth.home_url.
    origin = getattr(settings, 'PUBLIC_ORIGIN', '')
    if not isinstance(origin, str):
        return '', ''
    try:
        parts = urlsplit(origin)
        domain, _ = split_domain_port(parts.netloc)
        if (parts.scheme in ('http', 'https') and domain and parts.port != 0
                and parts.username is None and parts.password is None
                and origin == f'{parts.scheme}://{parts.netloc}'):
            return origin, parts.hostname
    except ValueError:
        pass
    return '', ''


def _missing_fields(config, provider):
    prefix = f'oauth_providers.{provider}.'
    return [field.label for field in OAuthFactory.login_for(provider).required
            if not field.configured(config.get(f'{prefix}{field.name}'))]


def _provider_problems(config, provider, required):
    missing = _missing_fields(config, provider)
    if missing:
        return missing, ''
    try:
        _validate_oauth(config, provider)
    except ConfigurationError as error:
        # Only field labels from the schema may appear in the report.
        field = error.field.removeprefix(f'oauth_providers.{provider}.')
        return [], dict(required).get(field) or _OTHER_FIELDS.get(field, '平台配置')
    return [], ''


def _mapping(config, provider):
    login = OAuthFactory.login_for(provider)
    if login.mapping_label:
        return (login.mapping_label,), False
    mapping = config.get_dict(f'oauth.user_identifier_mapping.{provider}')
    primary, fallback = mapping.get('primary', 'email'), mapping.get('fallback', [])
    if not isinstance(fallback, list) or any(
        not isinstance(item, str) or not item.strip() for item in (primary, *fallback)
    ):
        return (), True
    return (primary, *fallback), False


def _links(config, origin, path, realm, provider, enabled):
    realm_query = {'realm': realm} if config.has_realms else {}
    try:
        auth = reverse(f'auth_{provider}')
        provider_query = {}
    except NoReverseMatch:
        auth = reverse('auth')
        provider_query = {'provider': provider}
    planned = enabled if provider in enabled else [*enabled, provider]
    callback = callback_urls(origin, path, realm, len(config.realm_names()), planned)[provider]
    destinations = _ENTRY_LINKS
    if getattr(settings, 'CONTROL_ENABLED', False):
        destinations += (('操作记录菜单', 'history'),)
    links = []
    for label, destination in destinations:
        params = urlencode({**realm_query, **provider_query, 'next': destination})
        links.append((label, f'{origin}{auth}?{params}'))
    links.insert(1, ('授权回调 URL' if provider in enabled else '启用后的回调 URL', callback))
    change_query = f'?{urlencode(realm_query)}' if realm_query else ''
    links.append(('修改密码菜单（需原密码）', f"{origin}{reverse('changePassword')}{change_query}"))
    return links


def _settings_links(baseline, realm, provider, groups):
    realm_prefix = f'realms.{realm}.' if baseline.has_realms else ''
    with use_realm(realm, config=baseline):
        pinned = provider_registered(baseline, provider)
    prefix = f'{realm_prefix}oauth_providers.{provider}.'
    fallback = groups.get(f'{realm_prefix or "auth."}providers')
    group = next((module_id for path, module_id in groups.items() if path.startswith(prefix)), fallback)
    return pinned, _settings_url(group) if group else ''


def _office_setup(provider, links, origin, domain):
    values = {'origin': origin, 'domain': domain, 'home': '', 'callback': ''}
    if links:
        values['home'], values['callback'] = links[0][1], links[1][1]
    return [(title, [(key, label, values[key]) for key, label in fields], note)
            for title, fields, note in _OFFICE_SETUP.get(provider, ())]


def _permission_codes(provider, scope, mapping):
    fields = set(mapping)
    if provider == 'wework':
        return [('scope', '网页授权范围', scope)] if scope else []
    if provider == 'ding':
        codes = [
            ('token', '调用企业 API 基础权限', 'qyapi_base'),
            ('member', '成员信息读权限', 'qyapi_get_member'),
        ]
    elif provider == 'feishu':
        codes = [
            ('member', '获取通讯录基本信息', 'contact:contact.base:readonly'),
            ('status', '获取用户受雇信息', 'contact:user.employee:readonly'),
        ]
    else:
        return []
    if fields.intersection(EMAIL_FIELDS if provider == 'ding' else FIELD_ALIASES['email']):
        codes.append(('email', '邮箱等个人信息（当前映射需要）', 'fieldEmail') if provider == 'ding'
                     else ('email', '获取用户邮箱信息（当前映射需要）', 'contact:user.email:readonly'))
    if fields.intersection(FIELD_ALIASES['mobile']):
        codes.append(('mobile', '企业员工手机号信息（当前映射需要）', 'fieldMobile') if provider == 'ding'
                     else ('mobile', '获取用户手机号（当前映射需要）', 'contact:user.phone:readonly'))
    if provider == 'feishu' and fields.intersection(FIELD_ALIASES['userid']):
        codes.append(('user-id', '获取用户 User ID（当前映射需要）', 'contact:user.employee_id:readonly'))
    return codes


def _platforms(config, baseline, origin, domain, path, realm):
    enabled = config.enabled_providers()
    realm_count = len(config.realm_names())
    running_callbacks = callback_urls(origin, path, realm, realm_count, enabled)
    realm_prefix = f'realms.{realm}.' if config.has_realms else ''
    groups = {row['path']: row['module_id'] for row in describe_managed_fields(baseline)} if baseline else {}
    for provider, login in OAuthFactory.login_providers().items():
        name = login.admin_label or login.label
        required = tuple((field.name, field.label) for field in login.required)
        settings_prefix = f'oauth_providers.{provider}.'
        missing, invalid = _provider_problems(config, provider, required)
        mapping, mapping_invalid = _mapping(config, provider)
        scope = ''
        if provider == 'wework':
            try:
                scope = wework_scope(config)
            except ConfigurationError:
                invalid = invalid or '网页授权模式'
        links = _links(config, origin, path, realm, provider, enabled) if origin and path else []
        planned = ([item for item in enabled if item != provider] if provider in enabled else [*enabled, provider])
        planned_callbacks = callback_urls(origin, path, realm, realm_count, planned)
        pinned, settings_url = _settings_links(baseline, realm, provider, groups) if baseline else (None, '')
        yield {
            'id': provider,
            'name': name,
            'config_key': f'{realm_prefix}oauth_providers.{provider}',
            'enabled': provider in enabled,
            'missing': missing,
            'application_fields': [
                (field.label, field.configured(config.get(f'{settings_prefix}{field.name}')))
                for field in login.required if field.application_id
            ],
            'invalid': invalid,
            'scope': scope,
            'silent_scope': scope == WEWORK_SILENT_SCOPE,
            'mapping': mapping,
            'mapping_invalid': mapping_invalid,
            'links': links,
            'callback_changes': callback_changes(running_callbacks, planned_callbacks),
            'setup_groups': _office_setup(provider, links, origin, domain),
            'permission_codes': _permission_codes(provider, scope, mapping),
            'credential_fields': required if provider in _TOKEN_PROVIDERS else (),
            'verify_url': links[0][1] if links and provider in enabled and not (missing or invalid or mapping_invalid) else '',
            'pinned': pinned,
            'settings_url': settings_url,
            'can_test_token': provider in _TOKEN_PROVIDERS and not missing and pinned is not False,
        }


@console_access()
@require_GET
def app_integrations(request):
    if not request.console_can_view_integrations:
        return HttpResponseForbidden('当前账号没有查看应用集成的权限。')

    config = get_config()
    realms = config.realm_names()
    selection = request.GET.getlist('realm')
    if len(selection) > 1:
        raise Http404
    realm = selection[0] if selection else (request.console_realm or realms[0])
    if not request.console_is_system and realm != request.console_realm:
        return HttpResponseForbidden('当前账号没有此目录域的操作权限。')
    if realm not in realms:
        raise Http404

    suggested_path = config.get('oauth.redirect_url_prefix', '/resetPassword')
    path = suggested_path if suggested_path in (reverse('resetPassword'), reverse('unlockAccount')) else ''
    origin, domain = _site_origin()
    baseline = get_yaml_baseline() if request.console_managed_config else None
    with use_realm(realm, config=config):
        return render(request, 'control/integrations.html', {
            'realm': realm,
            'integration_realm_label': config.realm_label(realm),
            'realm_choices': [(name, config.realm_label(name)) for name in realms] if request.console_is_system else [],
            'origin': origin,
            'domain': domain,
            'https_origin': origin.startswith('https://'),
            'valid_callback_path': bool(path),
            'platforms': list(_platforms(config, baseline, origin, domain, path, realm)),
            'site_settings_url': _settings_url('public-origin') if baseline else '',
        })


def _check_result(request, realm, provider, outcome, message, status=200, wait=0):
    try:
        _admin_audit('app_integration_check', outcome, request=request, realm=realm, object_id=provider,
                     require_persistence=True)
    except AuditPersistenceError:
        return JsonResponse({'success': False, 'message': _CHECK_UNAVAILABLE}, status=503)
    response = JsonResponse({'success': outcome == 'success', 'message': message}, status=status)
    if wait:
        response['Retry-After'] = str(wait)
    return response


@console_access('system')
@require_POST
@csrf_protect
@sensitive_variables()
def check_integration(request, provider):
    from .integration_probe import TokenProbeResult, probe_application_token

    if provider not in _TOKEN_PROVIDERS:
        raise Http404
    config = get_config()
    realms = config.realm_names()
    selection = request.POST.getlist('realm')
    if (request.GET or request.FILES or len(selection) != 1 or selection[0] not in realms
            or any(key not in ('realm', 'csrfmiddlewaretoken') or len(values) != 1
                   for key, values in request.POST.lists())):
        return _check_result(request, request.console_realm or realms[0], provider, 'denied',
                             '请选择已部署的目录域。令牌检测读取当前运行配置。', status=400)

    realm = selection[0]
    with use_realm(realm, config=config):
        if _missing_fields(config, provider):
            return _check_result(request, realm, provider, 'denied', '请先补齐运行配置中的应用凭据。', status=400)
        if request.console_managed_config:
            baseline = get_yaml_baseline()
            with use_realm(realm, config=baseline):
                if not provider_registered(baseline, provider):
                    return _check_result(request, realm, provider, 'denied', '请先安装并注册此应用的配置模块。', status=400)
        try:
            allowed, wait = _credential_attempt_allowed(request, 'app-integration-check', request.user.pk)
        except (ValueError, RuntimeError, OSError, RedisError):
            return _check_result(request, realm, provider, 'failure', _CHECK_UNAVAILABLE, status=503)
        if not allowed:
            return _check_result(request, realm, provider, 'denied', '检测过于频繁，请稍后再试。', status=429, wait=wait)
        try:
            result = probe_application_token(config, provider)
        except Exception:
            return _check_result(request, realm, provider, 'failure', _CHECK_UNAVAILABLE, status=503)

    if result is TokenProbeResult.FEISHU_POLICY_DENIED:
        return _check_result(request, realm, provider, 'failure', _FEISHU_POLICY_DENIED, status=502)
    if result is not TokenProbeResult.SUCCESS:
        return _check_result(request, realm, provider, 'failure',
                             '未取得应用令牌。请核对运行配置中的应用凭据、应用状态和平台网络要求。', status=502)
    return _check_result(request, realm, provider, 'success', '已取得应用令牌。请从员工入口核对授权回调和身份映射。')
