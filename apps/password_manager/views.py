# -*- coding: utf-8 -*-
"""
密码管理视图
"""
from urllib.parse import urlencode, urlsplit
from django.utils.translation import gettext, gettext_lazy
from django.conf import settings
from django.shortcuts import render, redirect
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from apps.password_manager.branding import employee_site_title
from apps.password_manager.identity_scope import authorization_in_directory_scope
from apps.password_manager.metrics import observe_authentication
from apps.password_manager.navigation import employee_links
from apps.password_manager.oauth_entry import (
    OFFICE_PROVIDERS, build_callback_uri, callback_entry, office_client_providers, visible_login_providers,
)
from apps.password_manager.service import employee_operation_context, employee_provider_label, employee_realm_options
from utils.auth_routes import AUTH_ENTRY_NAME, OAUTH_CALLBACK_PARAMS, auth_entry_route, uses_legacy_auth_alias
from utils.config import get_config
from utils.config.realms import REALM_SESSION_KEY, current_realm, directory_login_enabled, enabled_providers, realm_names, use_realm
from utils.config.recovery import recovery_policy
from utils.oauth import get_oauth_factory
from utils.oauth.login import public_authorization_config, valid_directory_binding_attribute
from utils.logger_factory import get_logger
from utils.audit_logger import get_audit_logger
from utils.format_username import format2username, get_user_is_active, get_user_identifier
from utils.password_validator import get_password_validator
from apps.password_manager.response_handler import ResponseBuilder, SessionManager
from utils.config.sms_provider_contracts import is_legacy_sms_provider, sms_provider_extension
from utils.sms import SMSFactory, SMSCodeManager, MobileResolver
from utils.sms.errors import SMSException
from utils.ldap.factory import LDAPFactory
from utils.ldap.errors import LDAPException, LDAPErrorCode
from .directory_policy import OPERATION_UNSUPPORTED, UNSUPPORTED_MESSAGE, operation_supported

# 获取日志对象
logger = get_logger(__name__)
audit_logger = get_audit_logger()

# 获取配置
config = get_config()
oauth_factory = get_oauth_factory()

msg_template = 'messages.html'


class _CurrentProvider:
    def __getattr__(self, name):
        return getattr(oauth_factory.get_current_provider(), name)


provider = _CurrentProvider()


@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    """
    健康检查接口 - 用于容器心跳检测
    
    GET /healthz
    
    轻量级检测，仅验证 Django 服务已启动并能够处理请求。
    不检测外部依赖（LDAP、缓存等），确保快速响应。
    
    Returns:
        JsonResponse: {"status": "ok"}
    """
    return JsonResponse({"status": "ok"}, status=200)


def _get_home_url(request: HttpRequest) -> str:
    """获取 OAuth 回调使用的配置来源。"""
    public_origin = getattr(settings, 'PUBLIC_ORIGIN', None)
    if public_origin:
        return public_origin
    configured = config.get('oauth.home_url', 'localhost')
    if '://' not in configured:
        configured = f"{request.scheme}://{configured}"
    parsed = urlsplit(configured)
    return f"{parsed.scheme}://{parsed.netloc}"


def _get_session_id(request: HttpRequest) -> str:
    """获取会话ID用于日志追踪"""
    return request.session.session_key or 'unknown'


def _is_mobile_client(request: HttpRequest) -> bool:
    """
    检测是否为移动端客户端（钉钉/企业微信内置浏览器）
    
    Args:
        request: Django请求对象
        
    Returns:
        是否为移动端
    """
    user_agent = request.META.get('HTTP_USER_AGENT', '').lower()
    mobile_keywords = ['dingtalk', 'wxwork', 'micromessenger', 'mobile', 'android', 'iphone']
    return any(keyword in user_agent for keyword in mobile_keywords)


def _home_auth_redirect(request):
    office_providers = office_client_providers(request.META.get('HTTP_USER_AGENT', ''))
    if office_providers and config.get('app.auto_redirect_in_office_clients', True):
        if len(office_providers) != 1:
            return None
        office_provider = office_providers.pop()
        requested_realms = request.GET.getlist('realm')
        if requested_realms and requested_realms != [current_realm()]:
            return None
        realms = realm_names()
        candidates = []
        for name in requested_realms or realms:
            with use_realm(name):
                if office_provider in enabled_providers():
                    candidates.append(name)
        if len(candidates) != 1:
            return None
        params = {'next': 'serviceCenter'}
        if requested_realms or len(realms) > 1:
            params['realm'] = candidates[0]
        route, provider_params = auth_entry_route(office_provider)
        return _oauth_redirect(route, {**params, **provider_params})

    if not visible_login_providers(request, enabled_providers()):
        return None
    use_oauth = config.get('app.landing_page', 'index') == 'auth'
    redirect_mobile = config.get('app.auto_redirect_in_mobile', False) and _is_mobile_client(request)
    if not (use_oauth or redirect_mobile):
        return None
    params = {'next': 'serviceCenter'}
    if request.GET.getlist('realm') == [current_realm()]:
        params['realm'] = current_realm()
    return _oauth_redirect(AUTH_ENTRY_NAME, params)


def _home_authorization(request):
    if not hasattr(request, 'session'):
        return None
    saved_realm = request.session.get(REALM_SESSION_KEY)
    if saved_realm and saved_realm != current_realm():
        # 首页浏览另一个目录的入口时，原有会话仍由其登录目录验证。
        with use_realm(saved_realm):
            return SessionManager.get_authorization(request)
    return SessionManager.get_authorization(request)


@require_GET
@never_cache
def home(request: HttpRequest) -> HttpResponse:
    authorization = _home_authorization(request)
    if not authorization:
        destination = _home_auth_redirect(request)
        if destination is not None:
            return destination
    auth_options = employee_realm_options(request)
    authenticated = SessionManager.can_operate(authorization, 'query')
    return render(request, 'home.html', {
        'global_title': employee_site_title(config),
        'auth_options': auth_options,
        'default_realm': current_realm(),
        'enable_directory_login': directory_login_enabled(),
        'has_external_providers': any(option['providers'] for option in auth_options),
        'authenticated': authenticated,
        'employee_links': employee_links(config, authorization if authenticated else None),
    })


@never_cache
def index(request: HttpRequest, *, manual: bool = False) -> HttpResponse:
    """显示使用当前密码修改密码的表单。"""
    authorization = _home_authorization(request)
    if not manual and not authorization:
        destination = _home_auth_redirect(request)
        if destination is not None:
            return destination

    # 获取密码规则配置
    policy = get_password_validator().policy
    password_rules = {
        'min_length': policy.min_length,
        'max_length': policy.max_length,
        'require_uppercase': policy.require_uppercase,
        'require_lowercase': policy.require_lowercase,
        'require_digits': policy.require_digits,
        'require_special_chars': policy.require_special_chars,
    }
    current_authorization = authorization if SessionManager.can_operate(authorization, 'query') else None
    username = ''
    if current_authorization and current_authorization['provider'] != 'recovery':
        username = current_authorization['username']

    context = {
        'global_title': employee_site_title(config),
        'home_url': _get_home_url(request),
        'password_rules': password_rules,
        'realm_options': employee_realm_options(request, operation='change'),
        'change_unavailable': not operation_supported('change'),
        'multiple_directory_realms': len(realm_names()) > 1,
        'selected_realm': current_realm(),
        'employee_links': employee_links(config, current_authorization),
        'employee_change_username': username,
    }
    return render(request, 'index.html', context)


OAUTH_CALLBACKS = ('resetPassword', 'unlockAccount')
OAUTH_DESTINATIONS = (*OAUTH_CALLBACKS, 'serviceCenter', 'security', 'history')
OAUTH_MESSAGES = {
    OPERATION_UNSUPPORTED: UNSUPPORTED_MESSAGE,
    'INVALID_STATE': gettext_lazy('本次验证已失效，请重新验证身份。'),
    'INVALID_CODE': gettext_lazy('未能完成身份验证，请重新开始。'),
    'OAUTH_FAILED': gettext_lazy('未能验证身份，请重试。'),
    'EMPLOYEE_INACTIVE': gettext_lazy('无法确认员工身份，请联系 IT 服务台。'),
    'INVALID_IDENTITY': gettext_lazy('无法确认企业账号，请联系 IT 服务台。'),
    'ACCOUNT_NOT_FOUND': gettext_lazy('未能匹配企业账号，请联系 IT 服务台。'),
    'OAUTH_ERROR': gettext_lazy('暂时无法验证身份，请稍后重试。'),
    'SESSION_EXPIRED': gettext_lazy('本次验证已过期，请重新验证身份。'),
}


@require_GET
@never_cache
def auth(request: HttpRequest, *, route_provider=None) -> HttpResponse:
    """发起 OAuth，关联回调来源、当前浏览器和表单目的地。"""
    callbacks = {reverse(name): name for name in OAUTH_CALLBACKS}
    callback_path = config.get('oauth.redirect_url_prefix', '/resetPassword')
    if callback_path not in callbacks:
        return _oauth_failure('OAUTH_ERROR')

    default_destination = 'serviceCenter' if route_provider in OFFICE_PROVIDERS.values() else callbacks[callback_path]
    destination = request.GET.get('next', default_destination)
    if destination not in OAUTH_DESTINATIONS or len(request.GET.getlist('next')) > 1:
        return _oauth_failure('INVALID_STATE')

    operation = {'resetPassword': 'reset', 'unlockAccount': 'unlock'}.get(destination)
    providers = enabled_providers()
    requested_realms = request.GET.getlist('realm')
    requested_providers = request.GET.getlist('provider')
    realm = current_realm()
    if requested_realms and requested_realms != [realm]:
        return _oauth_failure('INVALID_STATE')
    if route_provider is not None:
        if requested_providers or route_provider not in providers or not uses_legacy_auth_alias(route_provider):
            return _oauth_failure('INVALID_STATE')
        requested_providers = [route_provider]
    if requested_providers and (len(requested_providers) != 1 or requested_providers[0] not in providers):
        return _oauth_failure('INVALID_STATE')

    supported = operation is None or operation_supported(operation)
    names = realm_names()
    realms = [realm] if requested_realms else names
    # Keep single-provider launch URLs and explicit workbench links backwards compatible.
    if not requested_providers and (len(realms) > 1 or len(providers) > 1) and (providers or not supported):
        options = employee_realm_options(request, destination, names=realms, operation=operation)
        if any(option['providers'] for option in options):
            return render(request, 'auth.html', {
                'global_title': employee_site_title(config),
                'auth_options': options,
                'multiple_realms': len(realms) > 1,
            })
        providers = []
    if not supported:
        return _oauth_redirect('messages', {'result': OPERATION_UNSUPPORTED})

    if not providers:
        if operation and recovery_policy(operation) and ('next' in request.GET or not directory_login_enabled()):
            return _recovery_redirect(operation, realm)
        params = {'realm': realm}
        if destination in ('security', 'history'):
            params['next'] = destination
        return _oauth_redirect('login', params)

    provider_type = requested_providers[0] if requested_providers else oauth_factory.default_provider_type()
    return _start_oauth(request, provider_type, callback_path, destination)


def _start_oauth(request, provider_type, callback_path, destination, *, continuation=None):
    realm = current_realm()
    names = realm_names()
    home_url = _get_home_url(request)
    entry = callback_entry(realm, provider_type, len(names), len(enabled_providers()))
    redirect_uri = build_callback_uri(home_url, callback_path, entry)
    try:
        login = oauth_factory.login_for(provider_type)
        if login is None:
            return _oauth_failure('OAUTH_ERROR', provider_type)
        if login.protocol == 'saml':
            from .saml import start_saml

            return start_saml(request, destination, continuation=continuation)
        selected = _oauth_provider(provider_type)
        exchange = login.prepare(selected) if login.prepare else {}
        pending = {'context': exchange, 'application': login.application(config, provider_type)}
        if continuation:
            pending['continuation'] = continuation
        previous_realm = request.session.get(REALM_SESSION_KEY, names[0])
        if previous_realm != realm:
            request.session.cycle_key()
        state = SessionManager.begin_oauth(request, provider_type, redirect_uri, destination, exchange=pending)
        request.session[REALM_SESSION_KEY] = realm
        oauth_config = public_authorization_config(
            login.authorize(selected, home_url, redirect_uri, state, exchange),
            provider=provider_type, label=employee_provider_label(provider_type), redirect_uri=redirect_uri, state=state,
        )
    except Exception:
        return _oauth_failure('OAUTH_ERROR', provider_type)

    if continuation and oauth_config.get('authorization_url') and oauth_config.get('frontend') != 'ding_sdk':
        response = redirect(oauth_config['authorization_url'])
        response['Referrer-Policy'] = 'no-referrer'
        return response
    return render(request, 'auth.html', {
        'global_title': employee_site_title(config),
        'oauth_config': oauth_config,
    })


def _oauth_provider(provider_type: str):
    if provider_type in OFFICE_PROVIDERS.values() and provider_type == oauth_factory.default_provider_type():
        return provider
    return oauth_factory.create_provider(provider_type)


def _oauth_redirect(destination: str, params=None) -> HttpResponse:
    url = reverse(destination)
    if params:
        url = f"{url}?{urlencode(params)}"
    response = redirect(url)
    response['Referrer-Policy'] = 'no-referrer'
    return response


def _recovery_redirect(operation, realm):
    if operation == 'unlock':
        params = {'operation': 'unlock'}
        if len(realm_names()) > 1:
            params['realm'] = realm
        return _oauth_redirect('recover', params)
    return _oauth_redirect('forgot_password', {'realm': realm})


def _oauth_failure(reason: str, provider_type: str = '') -> HttpResponse:
    audit_logger.log_oauth_failure(provider_type, reason)
    response = _oauth_redirect('messages', {'result': reason})
    response.sspp_metric_outcome = ('failure', reason)
    return response


@observe_authentication
def _oauth_callback(request: HttpRequest) -> HttpResponse:
    provider_type = ''
    try:
        states = request.GET.getlist('state')
        entries = request.GET.getlist('entry')
        issuers = request.GET.getlist('iss')
        if len(states) != 1 or len(entries) > 1 or len(issuers) > 1:
            return _oauth_failure('INVALID_STATE')

        home_url = _get_home_url(request)
        if request.build_absolute_uri(request.path) != f"{home_url}{request.path}":
            return _oauth_failure('INVALID_STATE')

        redirect_uri = build_callback_uri(home_url, request.path, entries[0] if entries else None)
        pending = SessionManager.consume_oauth_state(request, states[0], redirect_uri)
        if not pending:
            return _oauth_failure('INVALID_STATE')
        provider_type = pending['provider']
        login = oauth_factory.login_for(provider_type)
        if login is None or login.protocol != 'oauth':
            return _oauth_failure('INVALID_STATE', provider_type)
        exchange = pending.get('exchange') or {}
        application = exchange.get('application')
        continuation = exchange.get('continuation') if 'application' in exchange else None
        if 'application' in exchange:
            if application != login.application(config, provider_type):
                return _oauth_failure('INVALID_STATE', provider_type)
            exchange = exchange['context']
        if login.accepts_exchange and not login.accepts_exchange(exchange):
            return _oauth_failure('INVALID_STATE', provider_type)
        directory_binding = None
        if login.directory_binding_field is not None:
            directory_binding = (application or {}).get(login.directory_binding_field)
            if not valid_directory_binding_attribute(directory_binding):
                return _oauth_failure('INVALID_STATE', provider_type)

        codes = request.GET.getlist('code')
        if len(codes) != 1 or not codes[0]:
            return _oauth_failure('INVALID_CODE', provider_type)
        if 'error' in request.GET or 'error_description' in request.GET:
            return _oauth_failure('OAUTH_FAILED', provider_type)
        if not SessionManager.reserve_upstream_code(provider_type, codes[0]):
            return _oauth_failure('INVALID_CODE', provider_type)

        selected = _oauth_provider(provider_type)
        success, oauth_id, user_info = login.exchange(
            selected, codes[0], redirect_uri, exchange, issuers[0] if issuers else None,
        )
        if not success or not isinstance(oauth_id, str) or not oauth_id or not isinstance(user_info, dict):
            return _oauth_failure('OAUTH_FAILED', provider_type)
        if not get_user_is_active(user_info, provider_type):
            return _oauth_failure('EMPLOYEE_INACTIVE', provider_type)

        if directory_binding is None:
            success, identifier = get_user_identifier(user_info, provider_type, oauth_id=oauth_id, exchange=exchange)
            if not success:
                return _oauth_failure('INVALID_IDENTITY', provider_type)
            success, username = (
                login.map_username(identifier, exchange) if login.map_username else format2username(identifier)
            )
            if not success:
                return _oauth_failure('INVALID_IDENTITY', provider_type)

        with LDAPFactory.create_adapter() as adapter:
            if directory_binding is not None:
                if login.directory_binding_namespace is None:
                    identity = adapter.resolve_federated_identity(directory_binding, oauth_id)
                else:
                    identity = adapter.resolve_federated_identity(
                        directory_binding, oauth_id, namespace=login.directory_binding_namespace,
                    )
            elif '@' in identifier:
                identity = adapter.resolve_identity(username, mail=identifier)
            else:
                identity = adapter.resolve_identity(username)

        if continuation and identity['stable_id'] != continuation['stable_id']:
            return _oauth_failure('INVALID_IDENTITY', provider_type)
        SessionManager.bind_oauth_identity(
            request, identity['username'], identity['stable_id'], oauth_id, user_info, provider=provider_type,
            continuation=continuation,
        )
        if config.get('office_links.enabled', False) is True:
            try:
                from apps.control.office_links import record_oauth_office_link, supports_office_link

                if supports_office_link(provider_type):
                    record_oauth_office_link(
                        pending['realm'], identity['stable_id'], provider_type, selected, oauth_id, user_info, identifier,
                    )
            except Exception:
                logger.warning('授权成功后的可信办公账号关联暂不可用')
        audit_logger.log_oauth_success(provider_type, identity['username'], {})
        response = _oauth_redirect(pending['destination'])
        response.sspp_metric_outcome = ('success', '')
        return response
    except LDAPException as error:
        reason = 'ACCOUNT_NOT_FOUND' if error.code == LDAPErrorCode.ACCOUNT_NOT_FOUND else 'OAUTH_ERROR'
        return _oauth_failure(reason, provider_type)
    except Exception:
        return _oauth_failure('OAUTH_ERROR', provider_type)


def _render_authorized_form(request: HttpRequest, template: str) -> HttpResponse:
    if any(param in request.GET for param in OAUTH_CALLBACK_PARAMS):
        return _oauth_callback(request)

    operation = 'reset' if template == 'reset_password.html' else 'unlock'
    if not operation_supported(operation):
        return _oauth_redirect('messages', {'result': OPERATION_UNSUPPORTED})
    grant = SessionManager.get_authorization(request)
    if not SessionManager.can_operate(grant, operation):
        if grant and 'write_scope' in grant:
            callback_path = config.get('oauth.redirect_url_prefix', '/resetPassword')
            if callback_path not in {reverse(name) for name in OAUTH_CALLBACKS}:
                return _oauth_failure('OAUTH_ERROR')
            destination = 'resetPassword' if operation == 'reset' else 'unlockAccount'
            return _start_oauth(request, grant['provider'], callback_path, destination, continuation={
                'stable_id': grant['stable_id'], 'expires_at': grant['expires_at'], 'operation': operation,
            })
        if grant and grant['provider'] == 'directory' and recovery_policy(operation):
            return _recovery_redirect(operation, grant['realm'])
        return _oauth_redirect('messages', {'result': 'SESSION_EXPIRED'})
    recovery = grant['provider'] == 'recovery'
    context = {
        'global_title': employee_site_title(config),
        'username': grant['username'],
        'code': grant['code'],
        'independent_recovery': recovery,
        'enable_sms_verification': not recovery and config.get('sms.enabled', False),
        **employee_operation_context(operation, request=None if recovery else request, username=grant['username'], grant=grant),
    }
    if recovery:
        context.update(needs_email_factor=False, needs_totp_factor=False, verified_factors=[])
    return render(request, template, context)


@require_GET
@never_cache
def reset_password(request: HttpRequest) -> HttpResponse:
    return _render_authorized_form(request, 'reset_password.html')


@require_GET
@never_cache
def unlock_account(request: HttpRequest) -> HttpResponse:
    return _render_authorized_form(request, 'unlock.html')


@require_GET
@never_cache
def messages(request: HttpRequest) -> HttpResponse:
    """显示操作结果和站内导航。"""
    result = request.GET.get('result')
    if result in OAUTH_MESSAGES:
        unsupported = result == OPERATION_UNSUPPORTED
        context = {
            'msg': OAUTH_MESSAGES[result],
            'msg_type': 'error',
            'error_code': result,
            'button_url': reverse('serviceCenter') if unsupported else f"{reverse('auth')}?next=serviceCenter",
            'button_display': gettext('返回服务中心') if unsupported else gettext('重新验证身份'),
        }
    else:
        context = {
            'msg': request.GET.get('msg', ''),
            'button_url': reverse('index'),
            'button_display': gettext('返回首页'),
        }
    context['global_title'] = employee_site_title(config)
    return render(request, msg_template, context)


def _get_sms_authorization(request):
    username = request.POST.get('username', '').strip()
    code = request.POST.get('code', '').strip()
    if not username or not code:
        return None
    authorization = SessionManager.get_authorization(request)
    if not SessionManager.can_operate(authorization, 'oauth_factors'):
        return None
    if (not SessionManager.verify_auth_code(request, username, code)
            or not authorization_in_directory_scope(username, authorization['stable_id'])):
        return None
    return username, authorization['stable_id'], code, authorization['expires_at']


def send_sms_code(request: HttpRequest) -> HttpResponse:
    """Send a challenge for the authenticated employee's current authorization."""
    if request.method != 'POST':
        return ResponseBuilder.json_error(gettext("不支持的请求方法"))
    if not config.get('sms.enabled', False):
        return ResponseBuilder.json_error(gettext("短信验证未启用"), error_code="SMS_DISABLED")

    username = None
    try:
        authorization = _get_sms_authorization(request)
        if authorization is None:
            return ResponseBuilder.json_error(gettext("本次验证已过期，请重新验证身份。"), error_code="AUTH_EXPIRED")

        username, stable_id, code, expires_at = authorization
        if SessionManager.verify_sms_verification(request, username):
            return ResponseBuilder.json_error(gettext("已完成短信验证"), error_code="SMS_ALREADY_VERIFIED")
        provider_name = config.get('sms.provider', 'mock')
        legacy_dev_provider = (getattr(settings, 'SMS_LEGACY_DEV_PROVIDERS', False)
                               and is_legacy_sms_provider(provider_name))
        if not legacy_dev_provider and sms_provider_extension(provider_name, 'verification') is None:
            return ResponseBuilder.json_error(gettext('短信验证渠道暂不可用'), error_code='SMS_SEND_FAILED')
        code_manager = SMSCodeManager()
        oauth_user_info = SessionManager.get_oauth_user_info(request, username)
        mobile = MobileResolver().resolve_mobile(username, stable_id, oauth_user_info)
        wait_seconds = code_manager.reserve_send(mobile)
        if wait_seconds:
            audit_logger.log_security_event('sms_send_failed', 'SMS_RATE_LIMITED', username=username)
            return ResponseBuilder.json_error(
                message=gettext("发送过于频繁，请%(wait)s秒后再试") % {'wait': wait_seconds},
                error_code="SMS_RATE_LIMITED",
                data={'wait_seconds': wait_seconds},
            )

        challenge_key = code_manager.start_challenge(username, stable_id, code, expires_at)
        verification_code = code_manager.generate_code()
        sms_provider = SMSFactory.get_current_provider(capability=None if legacy_dev_provider else 'verification')
        sent, _ = sms_provider.send_verification_code(mobile=mobile, code=verification_code)
        if not sent:
            audit_logger.log_security_event('sms_send_failed', 'SMS_SEND_FAILED', username=username)
            return ResponseBuilder.json_error(gettext("短信发送失败，请稍后重试"), error_code="SMS_SEND_FAILED")

        expire_seconds = code_manager.record_delivery(challenge_key, mobile, verification_code, expires_at)
        audit_logger.log_security_event('sms_send_success', '', username=username)
        masked_mobile = f"{mobile[:3]}****{mobile[-4:]}"
        if mobile.startswith('+'):
            masked_mobile = '+****' + (mobile[-4:] if len(mobile) >= 9 else '')
        return ResponseBuilder.json_success(
            message=gettext("验证码已发送，请查收短信"),
            data={
                'mobile': masked_mobile,
                'expire_seconds': expire_seconds,
                'wait_seconds': code_manager.send_interval,
                'code_length': code_manager.code_length,
                'code_type': code_manager.code_type,
            },
        )
    except SMSException as error:
        audit_logger.log_security_event('sms_send_failed', error.error_code.value, username=username)
        return ResponseBuilder.json_error(gettext(error.get_user_message()), error_code=error.error_code.value)
    except Exception:
        logger.error("短信发送遇到系统错误")
        return ResponseBuilder.json_error(gettext("系统错误，请稍后重试"))


def verify_sms_code(request: HttpRequest) -> HttpResponse:
    """Consume the challenge so the same authorization can complete verification."""
    if request.method != 'POST':
        return ResponseBuilder.json_error(gettext("不支持的请求方法"))
    if not config.get('sms.enabled', False):
        return ResponseBuilder.json_error(gettext("短信验证未启用"), error_code="SMS_DISABLED")

    username = None
    try:
        authorization = _get_sms_authorization(request)
        if authorization is None:
            return ResponseBuilder.json_error(gettext("本次验证已过期，请重新验证身份。"), error_code="AUTH_EXPIRED")

        sms_code = request.POST.get('sms_code', '').strip()
        if not sms_code:
            return ResponseBuilder.json_error(gettext("请输入短信验证码"))

        username, stable_id, code, expires_at = authorization
        mobile = SMSCodeManager().verify_code(username, stable_id, code, expires_at, sms_code)
        if not SessionManager.store_sms_verification(request, username, mobile, code):
            return ResponseBuilder.json_error(gettext("本次验证已过期，请重新验证身份。"), error_code="AUTH_EXPIRED")

        audit_logger.log_security_event('sms_verify_success', '', username=username)
        return ResponseBuilder.json_success(gettext("验证成功"), {'username': username, 'verified': True})
    except SMSException as error:
        audit_logger.log_security_event('sms_verify_failed', error.error_code.value, username=username)
        return ResponseBuilder.json_error(gettext(error.get_user_message()), error_code=error.error_code.value)
    except Exception:
        logger.error("短信验证遇到系统错误")
        return ResponseBuilder.json_error(gettext("系统错误，请稍后重试"))
