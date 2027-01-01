import re
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.http.request import split_domain_port
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_POST
from redis.exceptions import RedisError

from apps.password_manager.oauth_entry import callback_changes, callback_urls, saml_acs_url
from utils.audit_logger import AuditPersistenceError
from utils.auth_routes import auth_entry_route
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.django_runtime import _validate_oauth
from utils.config.managed import describe_managed_fields
from utils.config.managed_identity import provider_registered
from utils.config.managed_runtime import get_yaml_baseline
from utils.config.realms import use_realm
from utils.oauth import OAuthFactory

from .config_text import oauth_label
from .config_views import _settings_url
from .integration_plugins import ProbeDiagnostic, console_integration
from .permissions import console_access
from .presentation import provider_label
from .views import _admin_audit, _credential_attempt_allowed


_ENTRY_LINKS = (
    (gettext_lazy('应用主页'), 'serviceCenter'),
    (gettext_lazy('重置密码菜单'), 'resetPassword'),
    (gettext_lazy('解锁账号菜单'), 'unlockAccount'),
    (gettext_lazy('安全中心菜单'), 'security'),
)
_CHECK_UNAVAILABLE = gettext_lazy('暂时无法完成应用令牌检测，请稍后重试。')
_VERIFY_LOGIN = gettext_lazy('在员工入口发起一次登录，确认回调成功并进入所选页面。')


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
    return [oauth_label(provider, field.label) for field in OAuthFactory.login_for(provider).required
            if not field.configured(config.get(f'{prefix}{field.name}'))]


def _provider_problems(config, provider, required, labels):
    missing = _missing_fields(config, provider)
    if missing:
        return missing, ''
    try:
        _validate_oauth(config, provider)
    except ConfigurationError as error:
        # Only field labels from the schema may appear in the report.
        field = error.field.removeprefix(f'oauth_providers.{provider}.')
        return [], dict(required).get(field) or labels.get(field, gettext('平台配置'))
    return [], ''


def _mapping(config, provider):
    login = OAuthFactory.login_for(provider)
    if login.mapping_label:
        return (oauth_label(provider, login.mapping_label),), False
    mapping = config.get_dict(f'oauth.user_identifier_mapping.{provider}')
    primary, fallback = mapping.get('primary', 'email'), mapping.get('fallback', [])
    if not isinstance(fallback, list) or any(
        not isinstance(item, str) or not item.strip() for item in (primary, *fallback)
    ):
        return (), True
    return (primary, *fallback), False


def _links(config, origin, path, realm, provider, enabled):
    realm_query = {'realm': realm} if config.has_realms else {}
    route, provider_query = auth_entry_route(provider)
    auth = reverse(route)
    planned = enabled if provider in enabled else [*enabled, provider]
    callback = callback_urls(origin, path, realm, len(config.realm_names()), planned)[provider]
    destinations = _ENTRY_LINKS
    if getattr(settings, 'CONTROL_ENABLED', False):
        destinations += ((gettext('操作记录菜单'), 'history'),)
    links = []
    for label, destination in destinations:
        params = urlencode({**realm_query, **provider_query, 'next': destination})
        links.append((label, f'{origin}{auth}?{params}'))
    links.insert(1, (gettext('授权回调 URL') if provider in enabled else gettext('启用后的回调 URL'), callback))
    change_query = f'?{urlencode(realm_query)}' if realm_query else ''
    links.append((gettext('修改密码菜单（需原密码）'), f"{origin}{reverse('changePassword')}{change_query}"))
    return links


def _saml_links(config, origin, realm):
    if not origin.startswith('https://'):
        return []
    params = {'provider': 'saml', 'next': 'serviceCenter'}
    if config.has_realms:
        params['realm'] = realm
    entry = f"{origin}{reverse('auth')}?{urlencode(params)}"
    links = [
        (gettext('员工门户'), entry),
        (gettext('断言使用者服务（ACS）地址'), saml_acs_url(origin, realm)),
    ]
    entity = config.get('oauth_providers.saml.sp_entity_id', '')
    if isinstance(entity, str) and entity:
        links.extend((
            (gettext('服务提供方实体 ID'), entity),
            (gettext('服务提供方元数据 URL'), origin + reverse('saml_metadata', kwargs={'realm': realm})),
        ))
    return links


def _settings_links(baseline, realm, provider, groups):
    realm_prefix = f'realms.{realm}.' if baseline.has_realms else ''
    with use_realm(realm, config=baseline):
        pinned = provider_registered(baseline, provider)
    prefix = f'{realm_prefix}oauth_providers.{provider}.'
    fallback = groups.get(f'{realm_prefix or "auth."}providers')
    group = next((module_id for path, module_id in groups.items() if path.startswith(prefix)), fallback)
    return pinned, _settings_url(group) if group else ''


def _office_setup(groups, links, origin, domain):
    values = {'origin': origin, 'domain': domain, 'home': '', 'callback': ''}
    if links:
        values['home'], values['callback'] = links[0][1], links[1][1]
    return [(title, [(key, label, values[key]) for key, label in fields], note)
            for title, fields, note in groups]


def _permission_codes(permissions, scope, mapping):
    fields = set(mapping)
    return [(item.key, item.label, scope if item.value is None else item.value)
            for item in permissions if (item.value is not None or scope)
            and (not item.mappings or fields.intersection(item.mappings))]


def _permission_instructions(integration, scope):
    scope_notes = dict(integration.scope_instructions)
    steps = integration.instructions + scope_notes.get(scope, scope_notes.get('', ()))
    # Template escaping still applies to every fragment, including code labels from translations.
    return [tuple((fragment, index % 2 == 1) for index, fragment in enumerate(re.split(r'<code>(.*?)</code>', str(step))))
            for step in steps or (_VERIFY_LOGIN,)]


def _platforms(config, baseline, origin, domain, path, realm):
    enabled = config.enabled_providers()
    realm_count = len(config.realm_names())
    running_callbacks = callback_urls(origin, path, realm, realm_count, enabled)
    realm_prefix = f'realms.{realm}.' if config.has_realms else ''
    groups = {row['path']: row['module_id'] for row in describe_managed_fields(baseline)} if baseline else {}
    for provider, login in OAuthFactory.login_providers().items():
        integration = console_integration(provider)
        name = provider_label(provider, login.admin_label or login.label)
        saml = login.protocol == 'saml'
        required = tuple((field.name, oauth_label(provider, field.label)) for field in login.required)
        settings_prefix = f'oauth_providers.{provider}.'
        labels = dict(integration.validation_labels)
        missing, invalid = _provider_problems(config, provider, required, labels)
        mapping, mapping_invalid = _mapping(config, provider)
        scope = ''
        if integration.scope_reader is not None:
            try:
                candidate_scope = integration.scope_reader(config)
                if candidate_scope in dict(integration.scope_instructions):
                    scope = candidate_scope
            except ConfigurationError:
                invalid = invalid or labels.get('scope', gettext('平台配置'))
        if saml:
            links = _saml_links(config, origin, realm)
        else:
            links = _links(config, origin, path, realm, provider, enabled) if origin and path else []
        planned = ([item for item in enabled if item != provider] if provider in enabled else [*enabled, provider])
        planned_callbacks = callback_urls(origin, path, realm, realm_count, planned)
        pinned, settings_url = _settings_links(baseline, realm, provider, groups) if baseline and not saml else (None, '')
        yield {
            'id': provider,
            'name': name,
            'protocol': login.protocol,
            'config_key': f'{realm_prefix}oauth_providers.{provider}',
            'enabled': provider in enabled,
            'missing': missing,
            'application_fields': [
                (oauth_label(provider, field.label), field.configured(config.get(f'{settings_prefix}{field.name}')))
                for field in login.required if field.application_id
            ],
            'invalid': invalid,
            'scope': scope,
            'mapping': mapping,
            'mapping_invalid': mapping_invalid,
            'links': links,
            'callback_changes': callback_changes(running_callbacks, planned_callbacks),
            'setup_groups': _office_setup(integration.setup_groups, links, origin, domain),
            'permission_codes': _permission_codes(integration.permissions, scope, mapping),
            'permission_instructions': _permission_instructions(integration, scope),
            'admin_links': integration.admin_links,
            'credential_fields': tuple(
                (key, label) for key, label in required if key != login.directory_binding_field
            ) if integration.show_credentials else (),
            'verify_url': links[0][1] if links and provider in enabled and not (missing or invalid or mapping_invalid) else '',
            'pinned': pinned,
            'settings_url': settings_url,
            'can_test_token': integration.token_probe is not None and not missing and pinned is not False,
        }


@console_access()
@require_GET
def app_integrations(request):
    if not request.console_can_view_integrations:
        return HttpResponseForbidden(gettext('当前账号没有查看应用集成的权限。'))

    config = get_config()
    realms = config.realm_names()
    selection = request.GET.getlist('realm')
    if len(selection) > 1:
        raise Http404
    realm = selection[0] if selection else (request.console_realm or realms[0])
    if not request.console_is_system and realm != request.console_realm:
        return HttpResponseForbidden(gettext('当前账号没有此目录域的操作权限。'))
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
        return JsonResponse({'success': False, 'message': str(_CHECK_UNAVAILABLE)}, status=503)
    response = JsonResponse({'success': outcome == 'success', 'message': str(message)}, status=status)
    if wait:
        response['Retry-After'] = str(wait)
    return response


@console_access('system')
@require_POST
@csrf_protect
@sensitive_variables()
def check_integration(request, provider):
    from .integration_probe import TokenProbeResult, probe_application_token

    if console_integration(provider).token_probe is None:
        raise Http404
    config = get_config()
    realms = config.realm_names()
    selection = request.POST.getlist('realm')
    if (request.GET or request.FILES or len(selection) != 1 or selection[0] not in realms
            or any(key not in ('realm', 'csrfmiddlewaretoken') or len(values) != 1
                   for key, values in request.POST.lists())):
        return _check_result(request, request.console_realm or realms[0], provider, 'denied',
                             gettext('请选择已部署的目录域。令牌检测读取当前运行配置。'), status=400)

    realm = selection[0]
    with use_realm(realm, config=config):
        if _missing_fields(config, provider):
            return _check_result(request, realm, provider, 'denied', gettext('请先补齐运行配置中的应用凭据。'), status=400)
        if request.console_managed_config:
            baseline = get_yaml_baseline()
            with use_realm(realm, config=baseline):
                if not provider_registered(baseline, provider):
                    return _check_result(request, realm, provider, 'denied', gettext('请先安装并注册此应用的配置模块。'), status=400)
        try:
            allowed, wait = _credential_attempt_allowed(request, 'app-integration-check', request.user.pk)
        except (ValueError, RuntimeError, OSError, RedisError):
            return _check_result(request, realm, provider, 'failure', _CHECK_UNAVAILABLE, status=503)
        if not allowed:
            return _check_result(request, realm, provider, 'denied', gettext('检测过于频繁，请稍后再试。'), status=429, wait=wait)
        try:
            result = probe_application_token(config, provider)
        except Exception:
            return _check_result(request, realm, provider, 'failure', _CHECK_UNAVAILABLE, status=503)

    if isinstance(result, ProbeDiagnostic):
        return _check_result(request, realm, provider, 'failure', result.message, status=502)
    if result is not TokenProbeResult.SUCCESS:
        return _check_result(request, realm, provider, 'failure',
                             gettext('未取得应用令牌。请核对运行配置中的应用凭据、应用状态和平台网络要求。'), status=502)
    return _check_result(request, realm, provider, 'success', gettext('已取得应用令牌。请从员工入口核对授权回调和身份映射。'))
