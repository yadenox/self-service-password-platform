from secrets import token_urlsafe

from django import forms
from django.core.cache import cache
from django.db import DatabaseError
from django.db.models import Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods
from redis.exceptions import RedisError

from utils.audit_logger import AuditPersistenceError
from utils.config.realms import realm_label, realm_names
from utils.ldap.errors import LDAPException
from utils.rate_limiter import cache_supports_atomic_operations

from . import directory_admin_actions as actions
from . import directory_roles, mfa
from .pagination import paginate, table_query
from .permissions import ROLE_LABELS, console_access
from .presentation import error_message


_PENDING = 'console_directory_confirmation'
_CONFIRM_SECONDS = 120
_SUBJECT_TYPES = {'user': gettext_lazy('目录用户'), 'group': gettext_lazy('目录组')}


class DomainForm(forms.Form):
    realm = forms.ChoiceField(label=gettext_lazy('目录域'))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['realm'].choices = [(name, realm_label(name)) for name in realm_names()]


class GrantForm(DomainForm):
    subject_type = forms.ChoiceField(label=gettext_lazy('授权对象'), choices=_SUBJECT_TYPES.items())
    identifier = forms.CharField(label=gettext_lazy('账号、组名或完整组 DN'), max_length=2048)
    role = forms.ChoiceField(label=gettext_lazy('角色'), choices=[(role, ROLE_LABELS[role]) for role in directory_roles.DIRECTORY_ROLES])


class ActivationForm(DomainForm):
    identifier = forms.CharField(label=gettext_lazy('目录账号'), max_length=255)


class RevokeForm(DomainForm):
    grant_id = forms.IntegerField(min_value=1, max_value=2**63 - 1)


def _render(request, *, grant_form=None, activation_form=None, status=200, **context):
    rows = directory_roles.list_directory_roles()
    filters = (
        ('realm', gettext('目录域'), tuple((name, realm_label(name)) for name in realm_names())),
        ('subject_type', gettext('授权对象'), tuple(_SUBJECT_TYPES.items())),
        ('role', gettext('角色'), tuple((role, ROLE_LABELS[role]) for role in directory_roles.DIRECTORY_ROLES)),
    )
    query = table_query(request, search_param='q', filters=filters)
    if term := query.get('q'):
        rows = rows.filter(Q(name__icontains=term) | Q(dn__icontains=term))
    rows = rows.filter(**{field: query[field] for field, _, _ in filters if field in query})
    page = paginate(request, rows, query=query, search_param='q', search_placeholder=gettext('搜索目录对象名称或 DN'),
                    filters=filters)
    for grant in page:
        grant.role_label = ROLE_LABELS[grant.role]
        grant.subject_label = _SUBJECT_TYPES[grant.subject_type]
    initial = {'realm': request.console_realm or realm_names()[0]}
    return render(request, 'control/directory_admin.html', {
        'grant_form': grant_form if grant_form is not None else GrantForm(initial=initial, auto_id='id_grant_%s'),
        'activation_form': activation_form if activation_form is not None else ActivationForm(initial=initial, auto_id='id_activation_%s'),
        'page': page, **context,
    }, status=status)


def _confirmation(request, action, realm, subject_type, subject, **scope):
    pending = {
        'token': token_urlsafe(32), 'expires_at': timezone.now().timestamp() + _CONFIRM_SECONDS,
        'action': action, 'realm': realm, 'subject_type': subject_type, 'subject': subject, **scope,
    }
    request.session[_PENDING] = pending
    return _render(request, confirmation=pending, realm_name=realm_label(realm),
                   subject_label=_SUBJECT_TYPES[subject_type], role_label=ROLE_LABELS.get(scope.get('role')))


def _confirmed_operation(request):
    pending = request.session.get(_PENDING)
    supplied = request.POST.getlist('confirmation')
    if (not pending or len(supplied) != 1 or pending['expires_at'] <= timezone.now().timestamp()
            or not constant_time_compare(supplied[0], pending['token']) or pending['realm'] not in realm_names()):
        raise actions.DirectoryAdminActionError(gettext('确认已失效，请重新查找并核对。'))
    if not cache_supports_atomic_operations():
        raise RuntimeError('Directory confirmations require an atomic cache')
    if not cache.add(f"console-directory:confirm:{pending['token']}", True, timeout=_CONFIRM_SECONDS):
        raise actions.DirectoryAdminActionError(gettext('确认已使用，请重新查找并核对。'))
    request.session.pop(_PENDING, None)
    return pending


@sensitive_variables()
def _apply_confirmation(request):
    pending = _confirmed_operation(request)
    action, realm, subject = pending['action'], pending['realm'], pending['subject']
    if action == 'grant':
        actions.grant_role(realm, pending['subject_type'], pending['identifier'], pending['role'],
                           actor=request.user, expected_stable_id=subject['stable_id'])
    elif action == 'revoke':
        actions.revoke_role(realm, pending['grant_id'], actor=request.user, expected_revision=pending['revision'])
    else:
        activation_code = actions.activate_user(realm, pending['identifier'], actor=request.user,
                                                expected_stable_id=subject['stable_id'])
        return render(request, 'control/directory_admin_activation.html', {
            'activation_code': activation_code, 'username': subject['name'], 'realm_name': realm_label(realm),
            'activation_minutes': mfa.ACTIVATION_MINUTES,
        })
    return redirect('console_directory_roles')


@sensitive_post_parameters()
@console_access('system', recent='always')
@require_http_methods(['GET', 'POST'])
@csrf_protect
def directory_admin(request):
    if not mfa.console_mfa_required():
        raise Http404
    if request.method == 'GET':
        return _render(request)

    try:
        action = request.POST.get('action')
        if action == 'confirm':
            return _apply_confirmation(request)
        request.session.pop(_PENDING, None)
        if action == 'cancel':
            return redirect('console_directory_roles')
        if action in ('grant_lookup', 'activation_lookup'):
            form_type = GrantForm if action == 'grant_lookup' else ActivationForm
            form = form_type(request.POST, auto_id='id_grant_%s' if form_type is GrantForm else 'id_activation_%s')
            if not form.is_valid():
                return _render(request, status=400, **{
                    'grant_form' if form_type is GrantForm else 'activation_form': form,
                })
            fields = form.cleaned_data
            realm, identifier = fields['realm'], fields['identifier']
            kind = fields.get('subject_type', 'user')
            subject = actions.lookup_subject(realm, kind, identifier)
            actions.audit_lookup(realm, request.user, subject)
            return _confirmation(request, 'grant' if form_type is GrantForm else 'activation', realm, kind, subject,
                                 identifier=identifier, role=fields.get('role'))
        if action == 'revoke_lookup':
            form = RevokeForm(request.POST)
            if not form.is_valid():
                return _render(request, status=400, error=gettext('请选择要撤回的授权。'))
            realm = form.cleaned_data['realm']
            grant = directory_roles.list_directory_roles(realm).filter(pk=form.cleaned_data['grant_id']).first()
            if grant is None:
                raise actions.DirectoryAdminActionError(gettext('此授权已撤回，请重新核对列表。'))
            return _confirmation(request, 'revoke', realm, grant.subject_type, {'name': grant.name, 'dn': grant.dn},
                                 role=grant.role, grant_id=grant.pk, revision=str(grant.revision))
        return _render(request, status=400, error=gettext('请选择要执行的操作。'))
    except (actions.DirectoryAdminActionError, directory_roles.DirectoryRoleError, mfa.ConsoleMFAError) as error:
        return _render(request, status=400, error=error_message(error))
    except LDAPException:
        return _render(request, status=400, error=gettext('无法在主目录确认该对象。请核对目录域和名称后重试。'))
    except (AuditPersistenceError, DatabaseError, OSError, RedisError, RuntimeError):
        return render(request, 'control/directory_admin.html', {
            'error': gettext('暂时无法处理目录授权，请稍后重试。'),
        }, status=503)
