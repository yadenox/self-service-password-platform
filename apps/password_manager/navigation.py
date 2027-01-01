from urllib.parse import urlencode

from django.utils.translation import gettext, gettext_lazy
from django.conf import settings
from django.urls import reverse

from apps.password_manager.directory_policy import operation_supported
from apps.password_manager.response_handler import SessionManager
from utils.auth_routes import AUTH_ENTRY_NAME, AUTH_ENTRY_NAMES
from utils.config import get_config
from utils.config.branding import normalize_text
from utils.config.recovery import recovery_policy


_SECURITY_PAGES = {'security', 'passkeys', 'personal_recovery_codes', 'personal_recovery_contacts'}
_OPERATIONS = {
    'reset': (
        'resetPassword', gettext_lazy('重置密码'), gettext_lazy('设置新密码'),
        'forgot_password', gettext_lazy('忘记密码'), gettext_lazy('验证身份后重置密码'),
    ),
    'unlock': (
        'unlockAccount', gettext_lazy('解锁账号'), gettext_lazy('解除账号锁定'),
        'recover', gettext_lazy('解锁账号'), gettext_lazy('验证身份后解除锁定'),
    ),
}


def employee_realm_label(name, *, config=None, show_single=False, fallback=''):
    config = get_config() if config is None else config
    names = config.realm_names()
    if len(names) == 1 and not show_single:
        return ''
    label = normalize_text(config.get(f'realms.{name}.label'))
    if label and label.lower() not in ('default', '默认目录'):
        return label
    organization = normalize_text(config.get(f'realms.{name}.branding.organization'))
    if organization:
        return organization
    if fallback:
        return fallback
    if len(names) == 1:
        return ''
    return gettext('组织 %(number)s') % {'number': names.index(name) + 1}


def _url(route, **query):
    base = reverse(route)
    return f'{base}?{urlencode(query)}' if query else base


def _link(route, label, description='', *, query=None, reauthorize_url=''):
    return {
        'route': route,
        'url': _url(route, **(query or {})),
        'label': label,
        'description': description,
        'reauthorize_url': reauthorize_url,
    }


def employee_links(config, grant):
    """Resolve employee actions in the active realm from its policy and the current grant."""
    realm = config.current_realm()
    explicit_realm = {'realm': realm} if len(config.realm_names()) > 1 else {}
    has_office_login = bool(config.enabled_providers())
    provider = grant.get('provider') if grant else None
    independent = provider == 'recovery'
    continuing = bool(grant and 'write_scope' in grant)

    def sign_in(destination):
        if provider == 'directory':
            return _url('login', next=destination, **explicit_realm)
        return _url(AUTH_ENTRY_NAME, next=destination, realm=realm, provider=provider)

    links = {'center': _link('serviceCenter', gettext('服务中心'))}
    if not independent:
        if operation_supported('change', config):
            links['change'] = _link(
                'changePassword', gettext('修改密码'), gettext('使用当前密码设置新密码'), query=explicit_realm,
            )
        if provider:
            links['center_reauthorize_url'] = sign_in('serviceCenter')

    for operation, spec in _OPERATIONS.items():
        if not operation_supported(operation, config):
            continue
        route, label, description, public_route, public_label, public_description = spec
        query = {'operation': 'unlock', **explicit_realm} if operation == 'unlock' else explicit_realm
        if continuing or SessionManager.can_operate(grant, operation):
            reauthorize_url = _url(public_route, **query) if independent else sign_in(route)
            links[operation] = _link(route, label, description, reauthorize_url=reauthorize_url)
        elif not independent and (has_office_login or recovery_policy(operation, config=config)):
            links[operation] = _link(public_route, public_label, public_description, query=query)

    if continuing or SessionManager.can_operate(grant, 'manage_factors'):
        links['security'] = _link(
            'security', gettext('安全中心'), gettext('管理验证与恢复方式'), reauthorize_url=sign_in('security'),
        )
        if (getattr(settings, 'CONTROL_ENABLED', False) and SessionManager.can_operate(grant, 'query')
                and operation_supported('query', config)):
            links['history'] = _link('history', gettext('操作记录'), reauthorize_url=sign_in('history'))
    elif not grant and (config.directory_login_enabled() or has_office_login):
        links['security_entry'] = _link('security', gettext('安全中心'), gettext('登录后管理验证与恢复方式'))
    return links


def employee_navigation(request, links):
    """Mark the active destination in the shared employee navigation."""
    route = getattr(getattr(request, 'resolver_match', None), 'url_name', '')
    if not route or route in AUTH_ENTRY_NAMES or route in {'login', 'verify'}:
        return []

    recovery_operation = request.GET.get('operation', 'reset') if route == 'recover' else None
    active = {
        'reset': route in {'resetPassword', 'forgot_password'} or recovery_operation == 'reset',
        'unlock': route == 'unlockAccount' or recovery_operation == 'unlock',
        'security': route in _SECURITY_PAGES,
    }
    items = []
    for key in ('center', 'change', 'reset', 'unlock', 'security', 'history'):
        if key not in links:
            continue
        link = links[key]
        selected = active.get(key, route == link['route'])
        current = ('page' if route == link['route'] else 'location') if selected else ''
        items.append({**link, 'current': current})
    return items
