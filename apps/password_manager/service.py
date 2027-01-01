from urllib.parse import urlencode

from django.utils.translation import gettext, gettext_lazy
from django.conf import settings
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.password_manager.branding import employee_display_context, employee_site_title
from apps.password_manager.navigation import employee_links, employee_realm_label
from apps.password_manager.oauth_entry import visible_login_providers
from apps.password_manager.response_handler import SessionManager
from utils.config import get_config
from utils.config.provider_locale import authentication_label
from utils.config.realms import current_realm, directory_login_enabled, enabled_providers, realm_names, use_realm
from utils.oauth import OAuthFactory


_EMPLOYEE_CAPABILITIES = ('reset', 'unlock', 'query', 'manage_factors')


def employee_provider_label(provider):
    if provider == 'directory':
        return gettext('账号密码')
    if provider == 'recovery':
        return gettext('账号找回')
    return authentication_label(provider, OAuthFactory.login_label(provider))


def login_label(provider, fallback):
    return get_config().get_dict('login.labels').get(provider, '').strip() or fallback


def ordered_methods(methods, *, select_primary=True):
    """Rank only available employee methods. Local administration stays separate."""
    config = get_config()
    preferred = config.get('login.primary', 'auto')
    order = config.get('login.order', [])

    def priority(item):
        login = OAuthFactory.login_for(item['provider'])
        return login.priority if login else 100

    def rank(item):
        key = item['provider']
        return (order.index(key) if key in order else len(order), priority(item), not item.get('current', True))

    result = sorted(methods, key=rank)
    if result and select_primary:
        primary = min(result, key=lambda item: (
            not item.get('current', True), item['provider'] != preferred, priority(item)))
        result.remove(primary)
        result.insert(0, primary)
    return result


def employee_methods(groups, *, options, password_url, multiple=False, select_primary=True,
                     password_label=gettext_lazy('企业账号登录')):
    methods = []
    label = login_label('directory', password_label)
    here = current_realm()
    current = [option for option in options if option['name'] == here]
    # The current form has an organization selector. Otherwise require an explicit switch.
    for option in current or options:
        methods.append(dict(key='directory', provider='directory', icon='account',
                            mode='directory' if current else 'redirect', current=bool(current),
                            label=label if current else f"{option['label']} · {label}",
                            url=password_url(option['name'])))
    for org in groups:
        for item in org['providers']:
            key = item['provider']
            login = OAuthFactory.login_for(key)
            label = item['label']
            methods.append(dict(item, key=key, mode='redirect', icon=login.icon,
                                label=f"{org['label']} · {label}" if multiple else label,
                                current=org['name'] == current_realm()))
    return ordered_methods(methods, select_primary=select_primary)


def employee_realm_options(request, destination='serviceCenter', *, names=None, operation=None):
    from .directory_policy import operation_supported

    auth_url = reverse('auth')
    options = []
    for name in realm_names() if names is None else names:
        with use_realm(name):
            if operation and not operation_supported(operation):
                continue
            providers = [
                {
                    'provider': provider,
                    'label': login_label(provider, employee_provider_label(provider)),
                    'url': f'{auth_url}?{urlencode({"realm": name, "provider": provider, "next": destination})}',
                }
                for provider in visible_login_providers(request, enabled_providers())
            ]
        options.append({'name': name, 'label': employee_realm_label(name), 'providers': ordered_methods(providers)})
    return options


def directory_login_options():
    options = []
    auth_url = reverse('login')
    for name in realm_names():
        with use_realm(name):
            if directory_login_enabled():
                options.append({
                    'name': name,
                    'label': employee_realm_label(name),
                    'url': f"{auth_url}?{urlencode({'realm': name})}",
                })
    return options


def employee_account_menu_context(request, grant, display):
    if not grant or not all(grant.get(field) for field in ('realm', 'username', 'stable_id')):
        return {}

    switch_groups = []
    if grant.get('provider') != 'recovery' and display['show_switch_account']:
        passwords = {option['name']: option['url'] for option in directory_login_options()}
        for directory in employee_realm_options(request):
            channels = directory['providers']
            if password_url := passwords.get(directory['name']):
                if channels:
                    password_url += '&method=directory'
                channels = ordered_methods([
                    {'provider': 'directory', 'label': login_label('directory', gettext('账号密码')), 'url': password_url},
                    *channels,
                ])
            if channels:
                switch_groups.append({'label': directory['label'], 'channels': channels})

    console_available = False
    if getattr(settings, 'CONTROL_ENABLED', False) and SessionManager.can_operate(grant, 'manage_factors'):
        from apps.control.directory_login import directory_console_available

        console_available = directory_console_available(grant)
    return {'switch_groups': switch_groups, 'console_available': console_available}


def employee_identity_context(authorization):
    from .directory_policy import operation_supported

    provider = authorization.get('provider', '') if authorization else ''
    return {
        'global_title': employee_site_title(),
        'authenticated': bool(authorization),
        'provider': provider,
        'employee_provider': employee_provider_label(provider),
        'can_operate': {
            operation: bool(authorization) and SessionManager.can_operate(authorization, operation)
            and (operation == 'manage_factors' or operation_supported(operation))
            for operation in _EMPLOYEE_CAPABILITIES
        },
    }


def employee_operation_context(operation, *, request=None, username=None, grant=None):
    from apps.password_manager.approvals import approval_required
    from apps.password_manager.factors import required_factors, verified_factors

    factors = required_factors()
    verified = verified_factors(request, username) if request and username else []
    if request and username and get_config().get('sms.enabled', False):
        if SessionManager.verify_sms_verification(request, username):
            verified.append('sms')
    return {
        'directory_realm': current_realm(),
        'directory_label': employee_realm_label(current_realm()),
        'operation_provider': employee_provider_label(grant['provider']) if grant else '',
        'multiple_realms': len(realm_names()) > 1,
        'needs_email_factor': 'email' in factors,
        'needs_totp_factor': 'totp' in factors,
        'needs_radius_factor': request is not None and 'radius' in factors,
        'verified_factors': verified,
        'approval_required': approval_required(operation),
        'employee_operation': operation,
        'employee_links': employee_links(get_config(), grant),
        'employee_display': employee_display_context(request, grant),
    }


@require_GET
@never_cache
def service_center(request):
    authorization = SessionManager.get_authorization(request)
    multiple_realms = len(realm_names()) > 1
    context = {
        **employee_identity_context(authorization),
        'employee_links': employee_links(get_config(), authorization),
        'employee_display': employee_display_context(request, authorization),
        'employee_multiple_realms': multiple_realms,
        'multiple_realms': multiple_realms,
    }
    if authorization:
        from apps.password_manager.approvals import approval_required
        from apps.password_manager.factors import required_factors

        context.update(
            username=authorization['username'],
            code=authorization['code'],
            directory_realm=current_realm(),
            directory_label=employee_realm_label(current_realm()),
            totp_enabled=context['can_operate']['manage_factors'] and 'totp' in required_factors(),
            approvals=[
                operation for operation in ('reset', 'unlock')
                if context['can_operate'][operation] and approval_required(operation)
            ],
        )
    else:
        groups = [option for option in employee_realm_options(request) if option['providers']]
        options = directory_login_options()

        def password_url(target):
            if multiple_realms:
                return reverse('login') + '?' + urlencode({'method': 'directory', 'realm': target})
            return reverse('login') + ('?method=directory' if groups else '')

        methods = employee_methods(groups, options=options, password_url=password_url, multiple=multiple_realms,
                                   password_label=gettext('账号密码登录'))
        if methods:
            context.update(entry_primary=methods[0], entry_others=methods[1:], mixed_methods=bool(groups and options))
    return render(request, 'service_center.html', context)
