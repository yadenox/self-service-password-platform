import os
import re
from functools import partial
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth.hashers import check_password
from django.db import DatabaseError
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods
from redis.exceptions import RedisError

from utils.audit_logger import AuditPersistenceError
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.directory_targets import managed_targets
from utils.config.extensions import module_catalog, unmanaged_providers
from utils.config.managed import same_config_value
from utils.config.realms import use_realm
from utils.graph_mail import GRAPH_BACKEND

from . import mfa
from .brand_editor import brand_editor_context
from .config_documents import (
    document_tools, edited_documents, editor_text, module_example, removed_overrides, section_insertions,
)
from .config_forms import CONFIRMATION_ACTIONS, RESTART_ACTIONS, SETTINGS_MODES, ConfigActionForm, ManagedSettingsForm
from .config_text import builtin_field, field_help, field_label
from .config_yaml import ConfigYamlError, parse_managed_yaml, yaml_fields
from .directory_security import ad_channel_binding_status
from .permissions import console_access, require_recent_console_mfa
from .presentation import configuration_checks, error_message, group_label
from .views import _credential_attempt_allowed


_TEMPLATE = 'control/config_settings.html'
_UNAVAILABLE = gettext_lazy('暂时无法读取或保存托管配置，请稍后重试。')
_CONFLICT = gettext_lazy('发布版本或本人的草稿已更新。请核对当前状态后再提交。')
_DESTINATION_CONFLICT = gettext_lazy('所选配置的凭据绑定与当前部署目标不一致。请选择兼容的历史版本，或恢复 YAML 基线。')
_BASELINE_CONFLICT = gettext_lazy('部署配置已有变化，当前托管设置无法完整读取。请核对部署 YAML 和已发布版本后再操作。')
_DRAFT_CONFLICT = gettext_lazy('草稿与当前部署配置不兼容。请撤回草稿，再基于已发布版本编辑。')
_RESTART_IN_PROGRESS = frozenset({'accepted', 'restarting', 'checking', 'busy'})
_RESTART_STATES = _RESTART_IN_PROGRESS | {'unavailable', 'idle', 'ready', 'failed'}
_RESTART_REASONS = frozenset({
    '', 'in_progress', 'rate_limited', 'id_conflict', 'invalid_request', 'request_too_large', 'request_timeout',
    'server_busy', 'shutting_down', 'preflight_failed', 'preflight_timeout', 'restart_failed', 'restart_timeout',
    'health_failed', 'health_timeout', 'finish_failed', 'finish_timeout', 'agent_error', 'forbidden',
    'version_conflict', 'nothing_pending', 'invalid_config', 'audit_failed', 'storage_unavailable',
    'socket_unavailable', 'timeout', 'invalid_response', 'interrupted', 'state_unavailable',
})
_RESTART_ID = re.compile(r'[0-9a-f]{32}\Z')
_MAX_VERSION = 2**63 - 1
_MANUAL_RESTART = {
    'compose': 'docker compose restart password-self-service',
    'linux': 'sspp restart',
    'systemd': 'systemctl restart sspp-app.service',
}
_CONFIG_CATEGORIES = {
    'site': gettext_lazy('站点'),
    'directory': gettext_lazy('目录与认证'),
    'policy': gettext_lazy('安全策略'),
    'notifications': gettext_lazy('通知'),
    'extensions': gettext_lazy('扩展'),
}
_CONFIG_SOURCES = {
    'managed': gettext_lazy('托管覆盖'),
    'deployment': gettext_lazy('部署 YAML'),
    'inherited': gettext_lazy('继承设置'),
    'default': gettext_lazy('应用默认值'),
    'unset': gettext_lazy('未设置'),
}
_MODULE_STATES = {
    'available': gettext_lazy('待配置'),
    'configured': gettext_lazy('已配置'),
    'enabled': gettext_lazy('已启用'),
    'disabled': gettext_lazy('已停用'),
    'missing': gettext_lazy('缺少模块'),
    'invalid': gettext_lazy('声明无效'),
    'import-error': gettext_lazy('加载失败'),
    'blocked': gettext_lazy('不可用'),
}
_RETIREMENT_STATES = frozenset({'available', 'configured', 'blocked'})
_LEGACY_SECTION = re.compile(r'(?:realms\.[a-z0-9_-]+\.)?(?:extensions|oauth_providers|sms)\.[a-z][a-z0-9_-]*')


class RestartPreflightError(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def _settings_url(group, **query):
    return reverse('console_settings') + '?' + urlencode({'group': group, **query})


def _settings_mode(request):
    query = request.POST if request.method == 'POST' else request.GET
    modes = query.getlist('mode')
    if len(modes) == 1 and modes[0] in SETTINGS_MODES:
        return modes[0]
    if modes and request.method == 'GET':
        raise Http404
    if request.method == 'GET':
        return 'yaml' if query.get('group') else 'yaml-all'
    return 'form'


def _mode_query(request):
    mode = _settings_mode(request)
    return {'mode': mode} if mode != 'form' or request.POST.get('mode') == 'form' else {}


def _yaml_scope(descriptions, group, mode):
    if mode == 'yaml-all':
        return descriptions
    return [item for item in descriptions if item['module_id'] == group]


def _provider_notices(fields, *, all_modules=False):
    from utils.oauth import OAuthFactory
    from utils.sms.factory import SMSFactory
    from apps.password_manager.office_notifications import office_message_rejections

    paths = {item['path'] for item in fields}
    oauth = any(path == 'auth.providers' or (path.startswith('realms.') and path.endswith('.providers'))
                for path in paths)
    return {
        'rejected': dict(OAuthFactory.rejected),
        'rejected_sms': dict(SMSFactory.rejected),
        'rejected_office': office_message_rejections(),
        'oauth': unmanaged_providers('oauth') if all_modules or oauth else (),
        'sms': unmanaged_providers('sms') if all_modules or 'sms.provider' in paths else (),
    }


def _unavailable_restart(reason='socket_unavailable'):
    return {'state': 'unavailable', 'id': '', 'version': 0, 'mode': '', 'reason': reason}


def _safe_restart_result(result):
    if not isinstance(result, dict):
        return _unavailable_restart('invalid_response')
    state, job_id, version, mode, reason = (result.get(key) for key in ('state', 'id', 'version', 'mode', 'reason'))
    if (not isinstance(state, str) or state not in _RESTART_STATES
            or not isinstance(job_id, str) or (job_id and not _RESTART_ID.fullmatch(job_id))
            or type(version) is not int or not 0 <= version <= _MAX_VERSION
            or mode not in ('', 'compose', 'systemd')
            or not isinstance(reason, str) or reason not in _RESTART_REASONS):
        return _unavailable_restart('invalid_response')
    return {'state': state, 'id': job_id, 'version': version, 'mode': mode, 'reason': reason}


def _agent_status():
    from . import restart

    try:
        return _safe_restart_result(restart.status())
    except (OSError, RuntimeError):
        return _unavailable_restart()


def _restart_snapshot(running, published):
    status = _agent_status()
    if status['state'] == 'ready' and running != status['version']:
        if published == status['version']:
            status['state'] = 'checking'
        else:
            status.update(state='idle', id='', version=0, reason='')
    return {**status, 'running_version': running, 'published_version': published}


def _restart_selection(request):
    jobs, targets = request.GET.getlist('restart'), request.GET.getlist('restart_target')
    if not jobs and not targets:
        return '', None
    if (len(jobs) != 1 or not _RESTART_ID.fullmatch(jobs[0]) or len(targets) != 1
            or not re.fullmatch(r'[0-9]{1,19}', targets[0]) or not 0 < int(targets[0]) <= _MAX_VERSION):
        raise Http404
    return jobs[0], int(targets[0])


def _restart_preflight(*, required=False):
    state = _agent_status()['state']
    if state in _RESTART_IN_PROGRESS:
        raise RestartPreflightError(gettext('服务正在处理重启，请等待完成后再提交。'), 409)
    if required and state == 'unavailable':
        raise RestartPreflightError(gettext('暂时无法连接重启代理。可单独发布配置，并按部署方式手动重启。'), 503)


def _restart_manual_command():
    kind = os.environ.get('SSPP_DEPLOYMENT_KIND')
    return _MANUAL_RESTART.get(kind, '')


def _descriptions(baseline, overrides):
    from utils.config.managed import describe_managed_fields

    return describe_managed_fields(baseline, overrides)


def _group_data(descriptions, baseline):
    groups = {}
    for item in descriptions:
        group = groups.setdefault(item['module_id'], {
            'id': item['module_id'], 'label': group_label(item),
            'category': item['category'], 'realm': item['realm'], 'paths': [], 'terms': [],
        })
        if item.get('yaml_first') and not item['read_only']:
            group['yaml_first'] = True
        group['paths'].append(item['path'])
        group['terms'].extend((item['path'], item['label'], field_label(item)))
    sections = {}
    for group in groups.values():
        category, realm = group['category'], group['realm']
        section = sections.setdefault((category, realm), {
            'realm_id': realm or '', 'label': _CONFIG_CATEGORIES[category], 'realm': baseline.realm_label(realm) if realm else '', 'groups': [],
        })
        group['search_text'] = ' '.join((
            str(section['label']), section['realm'], realm or '', group['label'], *group.pop('terms'),
        ))
        section['groups'].append(group)
    return list(groups.values()), list(sections.values())


def _resolve_group(descriptions, selected):
    ids = {item['module_id'] for item in descriptions}
    if selected in ids:
        return selected
    matches = {item['module_id'] for item in descriptions if item['group'] == selected}
    if not matches and selected.endswith(')') and ' (' in selected:
        section = selected.rsplit(' (', 1)[1][:-1]
        if _LEGACY_SECTION.fullmatch(section):
            matches = {item['module_id'] for item in descriptions if item['path'].startswith(f'{section}.')}
    if len(matches) != 1:
        raise Http404
    return matches.pop()


def _editor_overrides(state):
    draft = state['draft']
    return draft['overrides'] if draft and not draft.get('invalid') else state['active_overrides']


def _invalidate_draft(state, store, error):
    draft = state['draft']
    path = error.field if error.field in draft['overrides'] else None
    check = store.draft_issue('草稿无法通过当前配置校验。', path)
    return {**state, 'draft': {**draft, 'overrides': {}, 'invalid': True, 'checks': [check]}}


def _display_field_value(item, baseline):
    if item['secret']:
        return gettext('已配置') if item['configured'] else gettext('未配置')
    parts = item['path'].split('.')
    scoped = parts[0] == 'realms'
    if (parts[2:] if scoped else parts) == ['ldap', 'managed_targets']:
        realm = parts[1] if scoped else 'default'
        with use_realm(realm, config=baseline):
            targets = managed_targets(baseline, prefix=f'realms.{realm}.' if scoped else '')
        lines = []
        for index, target in enumerate(targets):
            host = f'[{target.host}]' if ':' in target.host else target.host
            replicas = (
                gettext('只读副本 %(hosts)s') % {'hosts': gettext('、').join(target.read_hosts)}
                if target.read_hosts else gettext('无只读副本')
            )
            label = gettext('部署基线 · ') if index == 0 else ''
            lines.append(f'{label}{host}:{target.port} · {replicas}')
        return '\n'.join(lines)
    value = item['current_value'] if item.get('status') == 'invalid' else item['value']
    if value is True or value is False:
        return gettext('启用') if value else gettext('停用')
    if isinstance(value, list):
        return '\n'.join(str(entry) for entry in value)
    return value


def _field_overview(fields, baseline, published_fields, running_fields):
    published = {item['path']: item for item in published_fields}
    running = {item['path']: item for item in running_fields}
    rows = []
    for item in fields:
        path = item['path']
        current = running.get(path)
        released = published.get(path)
        source = _CONFIG_SOURCES[item['source']]
        if item['status'] == 'invalid':
            source = gettext('%(source)s · 请核对现有值') % {'source': source}
        rows.append({
            'path': path, 'label': field_label(item), 'source': source,
            'running': _display_field_value(current, baseline) if current else None,
            'published': _display_field_value(released, baseline) if released else None,
            'editing': _display_field_value(item, baseline),
        })
    return rows


def _validation_message(error, descriptions):
    item = next((item for item in descriptions if item['path'] == error.field), None)
    if item:
        return gettext('「%(group)s」中的「%(field)s」未通过启动校验。') % {
            'group': group_label(item), 'field': field_label(item),
        }
    return gettext('配置未通过启动校验。请检查此分组及关联配置。')


def _display_diff(rows):
    states = {'已配置': gettext('已配置'), '未配置': gettext('未配置')}
    for row in rows:
        display = {**row, 'label': field_label(row)}
        if row['secret']:
            display.update(before=states.get(row['before'], row['before']), after=states.get(row['after'], row['after']))
        if row.get('source_note'):
            display['source_note'] = gettext(row['source_note'])
        yield display


def _render_settings(request, store, baseline, state, group, *, status=200, error='', wait=0,
                     preview=None, selected_version=None, submission=None, restart_error='', restart_tracking=None,
                     retirement=None):
    from .config_lifecycle import history_compatibility

    published = state['active_version']
    history = store.history(request.user)
    history_versions = {row['version'] for row in history if row['version'] != published}
    if selected_version not in (None, 0, published):
        history_versions.add(selected_version)
    compatibility = history_compatibility(request.user, sorted(history_versions)) if history_versions else {}
    comparison_checks = configuration_checks(compatibility.get(selected_version, ()))
    if comparison_checks:
        status = 409
    draft = state['draft']
    token = draft['token'] if draft else ''
    stale = bool(draft and (draft['base_version'] != published or draft.get('invalid')))
    diff = []
    oauth_callback_changes = []
    if preview is not None:
        diff = preview['diff']
        oauth_callback_changes = preview['oauth_callback_changes']
    elif selected_version is not None and not comparison_checks:
        diff = store.diff(request.user, published, selected_version)
    elif draft and not stale and status == 200:
        try:
            draft_preview = store.preview_draft(request.user, {}, expected_version=published, draft_token=token)
            diff = draft_preview['diff']
            oauth_callback_changes = draft_preview['oauth_callback_changes']
        except ConfigurationError as validation_error:
            state = _invalidate_draft(state, store, validation_error)
            draft = state['draft']
            stale, status = True, 409

    stored_overrides = _editor_overrides(state)
    submitted = submission or {}
    if preview is not None:
        overrides = preview['overrides']
    else:
        overrides = {path: value for path, value in stored_overrides.items() if path not in submitted.get('remove', ())}
        overrides.update(submitted.get('yaml_edits', {}))
    descriptions = _descriptions(baseline, overrides)

    documents = submitted.get('documents', state['active_documents'] if stale else state['documents'])
    text_changed = (store.document_changes(request.user, published, selected_version)
                    if selected_version is not None and not comparison_checks
                    else documents != state['active_documents'])
    running = state['runtime_version']
    restart_pending = (running or 0) != published and not state['same_runtime_settings']
    restart_status = _restart_snapshot(running or 0, published)
    restart_busy = restart_status['state'] in _RESTART_IN_PROGRESS
    restart_available = mfa.console_mfa_required() and not restart_busy and restart_status['state'] != 'unavailable'
    restart_job, restart_target = restart_tracking or (
        _restart_selection(request) if request.method == 'GET' else ('', None)
    )
    if not restart_job and restart_status['id'] and restart_status['version'] == published:
        restart_job, restart_target = restart_status['id'], published
    published_diff = []
    show_published_diff = restart_pending
    if show_published_diff:
        try:
            published_diff = store.diff(request.user, running or 0, published)
        except (store.ConfigStoreConflict, store.ConfigStoreIntegrityError, ConfigurationError):
            show_published_diff = False
    versions = []
    for version in history:
        issues = compatibility.get(version['version'], ())
        versions.append(dict(
            version, compatibility_checks=configuration_checks(issues),
            can_rollback=not restart_busy and not issues and version['version'] != published,
        ))
    groups, group_sections = _group_data(descriptions, baseline)
    current_group = next(item for item in groups if item['id'] == group)
    fields = _yaml_scope(descriptions, group, 'form')
    published_fields = descriptions if same_config_value(overrides, state['active_overrides']) else _descriptions(
        baseline, state['active_overrides'],
    )
    running_fields = published_fields
    if (running or 0) != published:
        running_fields = _descriptions(get_config(), {})
    field_overview = _field_overview(fields, baseline, published_fields, running_fields)
    field_sources = {row['path']: row['source'] for row in field_overview}
    catalog = [{
        'id': item['id'], 'label': item['label'], 'version': item['version'],
        'status': _MODULE_STATES.get(item['status'], gettext('待核对')), 'diagnostics': item['diagnostics'],
        'can_preview_retirement': item['status'] in _RETIREMENT_STATES,
        'groups': [group for group in groups if any(
            path.startswith(f'extensions.{item["id"]}.') or f'.extensions.{item["id"]}.' in path
            for path in group['paths']
        )],
    } for item in module_catalog(baseline, overrides=state['active_overrides'])]
    mode = _settings_mode(request)
    brand_group = any(item['path'].startswith('branding.') or '.branding.' in item['path'] for item in fields)
    if mode == 'form' and not brand_group:
        mode = 'yaml'
    yaml_mode = mode != 'form'
    yaml_scope = _yaml_scope(descriptions, group, mode)
    form = ManagedSettingsForm([item for item in fields if item['secret']] if yaml_mode else fields)
    if preview is None:
        form.initial.update(submitted.get('values', {}))
    paths = {item['path'] for item in fields}
    directory_realm = next((realm for realm in baseline.realm_names()
                            if (f'realms.{realm}.ldap.type' if baseline.has_realms else 'ldap.type') in paths), None)
    if mode == 'yaml-all' and directory_realm is None:
        directory_realm = next(iter(baseline.realm_names()), None)
    directory_channel_binding = None
    targets = ()
    ldap_prefix = ''
    if directory_realm is not None:
        from utils.config.directory_targets import managed_targets
        ldap_prefix = f'realms.{directory_realm}.' if baseline.has_realms else ''
        with use_realm(directory_realm, config=baseline):
            targets = managed_targets(baseline, prefix=ldap_prefix)
        running_config = get_config()
        if directory_realm in running_config.realm_names():
            with use_realm(directory_realm, config=running_config):
                directory_channel_binding = ad_channel_binding_status(running_config)
    edit_fields = [{
        'field': form[path], 'source': field_sources[path],
        'restore_name': f'restore-{path}' if path in stored_overrides else '',
        'restore_checked': path in submitted.get('remove', ()), 'invalid': path in submitted.get('errors', ()),
    } for path in form.fields]
    brand_editor = brand_editor_context(baseline, descriptions, overrides, fields[0]['group'], edit_fields) if not yaml_mode else None
    response = render(request, _TEMPLATE, {
        'groups': groups,
        'group_sections': group_sections,
        'realm_options': {name: baseline.realm_label(name) for name in baseline.realm_names()},
        'directory_targets': targets, 'ldap_prefix': ldap_prefix,
        'directory_group': directory_realm is not None,
        'group_label': current_group['label'],
        'uses_graph_email': group == 'email' and settings.EMAIL_BACKEND == GRAPH_BACKEND,
        'group': group,
        'module_catalog': catalog,
        'retirement': retirement,
        'field_overview': field_overview,
        'form': form,
        'edit_fields': edit_fields,
        'settings_mode': mode,
        'editor_mode': 'yaml' if yaml_mode else 'form',
        'yaml_scope': 'all' if mode == 'yaml-all' else 'group',
        'yaml_available': any(not item['read_only'] for item in fields),
        'yaml_all_available': any(not item['read_only'] for item in descriptions),
        'yaml_text': editor_text([item for item in yaml_scope if item['path'] not in submitted.get('remove', ())],
                                 baseline, documents, '*' if mode == 'yaml-all' else group) if yaml_mode else '',
        'document_tools': document_tools(descriptions) if mode == 'yaml-all' and not stale else None,
        'directory_links': [g for g in groups if any(p.endswith('.ldap.type') for p in g['paths'])],
        'brand_links': [g for g in groups if any(p.startswith('branding.') or '.branding.' in p for p in g['paths'])],
        'yaml_example': module_example(yaml_scope) if mode == 'yaml' else '',
        'text_changed': text_changed,
        'text_only': text_changed and not diff,
        'yaml_removed': submitted.get('remove', ()),
        'yaml_restore_paths': [item['path'] for item in yaml_scope if not item['read_only']
                               and item['path'] in stored_overrides] if yaml_mode else [],
        'yaml_retained_edits': bool(submitted.get('yaml_edits')),
        'yaml_secret_fields': [{
            **{key: item[key] for key in ('path', 'configured', 'max_length')},
            'label': field_label(item),
            'group': group_label(item),
            'help_text': field_help(item) if builtin_field(item['path']) else '',
            'name': f'config-{item["path"]}',
        } for item in yaml_scope if yaml_mode and item['secret'] and not item['read_only']],
        'unmanaged_providers': _provider_notices(fields, all_modules=mode == 'yaml-all'),
        'brand_editor': brand_editor, 'brand_group': brand_group,
        'editable_fields': bool(edit_fields),
        'read_only_fields': [dict(label=field_label(item), path=item['path'], display=_display_field_value(item, baseline))
                             for item in yaml_scope if item['read_only']],
        'show_directory_check': directory_realm is not None,
        'directory_check_realm': directory_realm,
        'directory_check_label': baseline.realm_label(directory_realm) if directory_realm is not None else '',
        'directory_channel_binding': directory_channel_binding,
        'diff': list(_display_diff(diff)),
        'oauth_callback_changes': oauth_callback_changes,
        'diff_is_preview': preview is not None,
        'unsaved_changes': submission is not None,
        'selected_version': selected_version,
        'comparison_checks': comparison_checks,
        'has_selected_version': selected_version is not None,
        'versions': versions,
        'running_version': running,
        'published_version': published,
        'published_source': state['active_source'],
        'restart_pending': restart_pending,
        'restart_available': restart_available,
        'restart_status': restart_status,
        'restart_job_id': restart_job,
        'restart_target': restart_target,
        'restart_busy': restart_busy,
        'can_restart': restart_pending and restart_available and published > (running or 0),
        'restart_manual_command': _restart_manual_command(),
        'restart_error': restart_error,
        'published_diff': list(_display_diff(published_diff)),
        'show_published_diff': show_published_diff,
        'draft_exists': bool(draft),
        'draft_stale': stale,
        'draft_invalid': bool(draft and draft.get('invalid')),
        'draft_checks': configuration_checks(draft.get('checks', ())) if draft else (),
        'draft_conflict_message': _DRAFT_CONFLICT,
        'can_publish': bool(draft and not stale and not restart_busy and submission is None and preview is None),
        'expected_version': published,
        'draft_revision': token,
        'error': error,
    }, status=status)
    if wait:
        response['Retry-After'] = str(wait)
    return response


@console_access('system')
@require_GET
def branding_settings(request):
    if not request.console_managed_config:
        raise Http404
    return redirect(_settings_url('appearance', mode='form'))


@console_access('system')
@require_GET
def restart_status(request):
    if request.console_file_config:
        raise Http404
    from utils.config.managed_runtime import get_managed_runtime_version

    from .config_store import get_published_version

    if not request.console_managed_config:
        raise Http404
    running = get_managed_runtime_version() or 0
    try:
        published = get_published_version()
    except DatabaseError:
        return JsonResponse({**_unavailable_restart('storage_unavailable'),
                             'running_version': running, 'published_version': 0}, status=503)
    return JsonResponse(_restart_snapshot(running, published))


def _version_selection(request, key='version'):
    versions = request.GET.getlist(key)
    if not versions:
        return None
    if len(versions) != 1 or len(versions[0]) > 19 or not versions[0].isascii() or not versions[0].isdigit():
        raise Http404
    version = int(versions[0])
    if version > 2**63 - 1:
        raise Http404
    return version


def _retirement_preview(request, store):
    from .config_lifecycle import preview_retirement

    modules = request.GET.getlist('retire')
    expected = _version_selection(request, 'retire_version')
    if not modules and expected is None:
        return None
    if len(modules) != 1 or expected is None:
        raise Http404
    try:
        return preview_retirement(request.user, modules[0], expected_version=expected)
    except (store.ConfigStoreConflict, store.ConfigStoreAccessError):
        raise
    except store.ConfigStoreError:
        return {'error': gettext('暂时无法预演移除。请确认当前版本仍包含此扩展的声明，再检查发布版本。')}


def _request_config_restart(request, store, baseline, state, group, target, *, just_published=False):
    from . import restart

    try:
        result = _safe_restart_result(restart.request_restart(request, target))
    except (OSError, DatabaseError, AuditPersistenceError, RuntimeError):
        result = _unavailable_restart('invalid_response')
    if (result['state'] in ('accepted', 'restarting', 'checking', 'ready')
            and result['id'] and result['version'] == target):
        return redirect(_settings_url(group, **_mode_query(request), restart=result['id'], restart_target=target))

    response_status = 503
    tracking = None
    if result['reason'] in ('timeout', 'socket_unavailable', 'invalid_response', 'request_timeout') or result['state'] in (
        'accepted', 'restarting', 'checking', 'ready',
    ):
        error = gettext('暂时无法确认重启请求是否受理。请查看重启状态后再操作。')
        if result['id'] and result['version'] == target:
            tracking = (result['id'], target)
    elif result['state'] == 'busy' or result['reason'] == 'in_progress':
        error = gettext('已有重启任务正在处理。请查看重启状态。')
        response_status = 409
    elif result['reason'] in ('version_conflict', 'nothing_pending'):
        error = gettext('当前发布或运行版本已变化，请核对后再提交。')
        response_status = 409
    else:
        error = gettext('重启申请未受理。请核对重启代理和部署配置。')
    if just_published:
        error = gettext('配置版本 %(version)s 已发布。%(error)s') % {'version': target, 'error': error}
        try:
            state = store.get_editor_state(request.user)
        except (store.ConfigStoreError, DatabaseError, RuntimeError, OSError):
            return render(request, _TEMPLATE, {'error': error}, status=response_status)
    return _render_settings(request, store, baseline, state, group, status=response_status, restart_error=error,
                            restart_tracking=tracking)


@sensitive_variables()
def _posted_form_changes(request, form, fields, restores, baseline):
    from utils.config.managed import merge_overrides

    remove = [path for name, path in restores.items() if request.POST.get(name) == 'on']
    if remove:
        form_data = request.POST.copy()
        for path in remove:
            form_data.pop(form.add_prefix(path), None)
        form = ManagedSettingsForm(fields, form_data)
    error = form.error_message()
    changes = {path: value for path, value in form.changes().items() if path not in remove}
    safe_edits = {}
    for path, value in changes.items():
        item = form.descriptions[path]
        if item['secret']:
            continue
        if item['kind'] == 'json':
            try:
                merge_overrides(baseline, {path: value})
            except ConfigurationError:
                continue
        safe_edits[path] = value
    submission = {'values': safe_edits, 'remove': remove, 'errors': set(form.errors)}
    return changes, remove, submission, error


@sensitive_variables()
def _yaml_error_submission(baseline, parsed_edits):
    from utils.config.managed import merge_overrides

    try:
        merge_overrides(baseline, parsed_edits)
        return {'yaml_edits': parsed_edits}
    except ConfigurationError:
        valid_edits = {}
        for path, value in parsed_edits.items():
            try:
                merge_overrides(baseline, {path: value})
            except ConfigurationError:
                continue
            valid_edits[path] = value
        return {'yaml_edits': valid_edits}


@sensitive_variables()
def _submit(request, store, baseline, state, group, descriptions):
    directory_admin = request.console_is_directory
    action_data = request.POST.copy()
    if 'group' in action_data:
        action_data['group'] = group
    action_form = ConfigActionForm(action_data, directory=directory_admin)
    fields = _yaml_scope(descriptions, group, 'form')
    mode = _settings_mode(request)
    scope = _yaml_scope(descriptions, group, mode)
    form_fields = fields if mode == 'form' else [item for item in scope if item['secret']]
    form = ManagedSettingsForm(form_fields, request.POST)
    allowed = {*action_form.fields, 'csrfmiddlewaretoken'}
    restores = {}
    if request.POST.get('action') in ('save', 'preview'):
        allowed.update(form.add_prefix(path) for path in form.fields)
        if mode == 'form':
            restores = {f'restore-{path}': path for path in form.fields if path in _editor_overrides(state)}
            allowed.update(restores)
        else:
            allowed.add('yaml_text')
            if mode == 'yaml-all' and request.POST.get('full_document') == '1':
                allowed.add('full_document')
            restores = {f'restore-{path}': path for path in (*yaml_fields(scope), *form.fields)
                        if path in _editor_overrides(state)}
            allowed.update(restores)
    if (request.FILES or any(key not in allowed or len(values) != 1 for key, values in request.POST.lists())
            or not action_form.is_valid()):
        return _render_settings(request, store, baseline, state, group, status=400, error=gettext('请核对提交的配置项目。'))

    data = action_form.cleaned_data
    action = data['action']
    token = data['draft_revision'] or None
    expected = data['expected_version']
    if state['draft'] and state['draft'].get('invalid') and action in ('save', 'preview', 'publish', 'publish_restart'):
        return _render_settings(request, store, baseline, state, group, status=409)
    if action in RESTART_ACTIONS and not mfa.console_mfa_required():
        return HttpResponseForbidden(gettext('请先启用管理控制台多因素验证。'))
    if action == 'rollback':
        from .config_lifecycle import history_compatibility

        target = data['version']
        if target and history_compatibility(request.user, [target]).get(target):
            return _render_settings(request, store, baseline, state, group, status=409, selected_version=target)
    if action in CONFIRMATION_ACTIONS:
        reverify = require_recent_console_mfa(request)
        if reverify is not None:
            return reverify
        try:
            allowed, wait = _credential_attempt_allowed(request, 'managed-config-confirm', request.user.pk)
        except (ValueError, RuntimeError, OSError, RedisError):
            return _render_settings(request, store, baseline, state, group, status=503,
                                    error=gettext('暂时无法验证管理身份，请稍后重试。'))
        if not allowed:
            return _render_settings(request, store, baseline, state, group, status=429, wait=wait,
                                    error=gettext('确认次数过多，请稍后重试。'))
        if directory_admin:
            verified = mfa.verify_console_session_totp(request, data['totp'])
            error = gettext('动态口令未通过验证，请等下一枚口令后重试。')
        else:
            verified = data['password'] and check_password(data['password'], request.user.password)
            error = gettext('控制台登录密码不正确。')
        if not verified:
            return _render_settings(request, store, baseline, state, group, status=401,
                                    error=error)

    if action in ('save', 'preview'):
        documents = state['documents']
        if mode == 'form':
            changes, remove, submission, error = _posted_form_changes(request, form, fields, restores, baseline)
            if error:
                return _render_settings(request, store, baseline, state, group, status=400,
                                        error=error, submission=submission)
        else:
            remove = [path for name, path in restores.items() if request.POST.get(name) == 'on']
            submission = {}
            try:
                if not yaml_fields(scope) and not form.fields:
                    raise ConfigYamlError(gettext('当前范围没有可在 YAML 中编辑的字段。'))
                source = request.POST.get('yaml_text', '')
                parsed_edits = parse_managed_yaml(source, scope)
                if 'full_document' in allowed:
                    for path in removed_overrides(source, scope, _editor_overrides(state)):
                        if path not in remove:
                            remove.append(path)
                store.check_stored_secrets(request.user, source, baseline, descriptions, {
                    path: request.POST.get(form.add_prefix(path)) for path in form.fields
                })
                documents = edited_documents(source, scope, baseline, documents,
                                             '*' if mode == 'yaml-all' else group)
                if parsed_edits.keys() & set(remove) or any(request.POST.get(form.add_prefix(path)) for path in remove):
                    raise ConfigYamlError(gettext('同一字段不能同时修改和恢复，请保留原值后再选择恢复。'))
            except ConfigYamlError as error:
                return _render_settings(request, store, baseline, state, group, status=400,
                                        error=error_message(error), submission=submission)
            error = form.error_message()
            if error:
                return _render_settings(request, store, baseline, state, group, status=400, error=error,
                                        submission=_yaml_error_submission(baseline, parsed_edits))
            changes = {**parsed_edits, **form.changes()}
            submission = {'remove': remove, 'documents': documents}
        try:
            if action == 'preview':
                preview = store.preview_draft(request.user, changes, expected_version=expected, draft_token=token,
                                              remove=remove)
                return _render_settings(request, store, baseline, state, group, preview=preview, submission=submission)
            if changes or remove or documents != state['documents']:
                store.save_draft(request.user, changes, expected_version=expected, draft_token=token,
                                 remove=remove, documents=documents)
            else:
                draft = state['draft']
                if (expected != state['active_version'] or token != (draft['token'] if draft else None)
                        or (draft and draft['base_version'] != expected)):
                    raise store.ConfigStoreConflict
        except ConfigurationError as error:
            if mode != 'form':
                submission = _yaml_error_submission(baseline, parsed_edits)
            return _render_settings(request, store, baseline, state, group, status=400,
                                    error=_validation_message(error, descriptions), submission=submission)
    elif action == 'discard':
        store.discard_draft(request.user, draft_token=token)
    elif action == 'restart':
        if expected != state['active_version']:
            raise store.ConfigStoreConflict
        if expected <= (state['runtime_version'] or 0) or state['same_runtime_settings']:
            raise RestartPreflightError(gettext('当前配置已生效，无需重启。'), 409)
        _restart_preflight(required=True)
        return _request_config_restart(request, store, baseline, state, group, expected)
    elif action in ('publish', 'publish_restart'):
        restart_after_publish = action == 'publish_restart'
        if restart_after_publish and state['documents'] != state['active_documents']:
            saved = store.preview_draft(request.user, {}, expected_version=expected, draft_token=token)
            if not saved['diff']:
                restart_after_publish = False
        published = store.publish(request.user, expected_version=expected, draft_token=token,
                                  before_write=partial(_restart_preflight, required=restart_after_publish))
        if restart_after_publish:
            return _request_config_restart(request, store, baseline, state, group, published, just_published=True)
    else:
        target = 0 if action == 'yaml' else data['version']
        store.rollback(request.user, target, expected_version=expected, before_write=_restart_preflight)
    return redirect(_settings_url(group, **_mode_query(request)))


@sensitive_post_parameters()
@console_access('system')
@require_http_methods(('GET', 'POST'))
@csrf_protect
def config_settings(request):
    if request.console_file_config:
        from .file_config import settings_editor
        return settings_editor(request)

    from utils.config.managed_runtime import get_yaml_baseline

    from . import config_store as store

    if not request.console_managed_config:
        raise Http404

    try:
        baseline = get_yaml_baseline()
        state = store.get_editor_state(request.user)
        try:
            descriptions = _descriptions(baseline, _editor_overrides(state))
        except ConfigurationError as validation_error:
            if not state['draft'] or state['draft'].get('invalid'):
                raise
            descriptions = _descriptions(baseline, state['active_overrides'])
            state = _invalidate_draft(state, store, validation_error)
        query = request.POST if request.method == 'POST' else request.GET
        groups = query.getlist('group')
        if len(groups) > 1:
            raise Http404
        invalid_draft = bool(state['draft'] and state['draft'].get('invalid'))
        group = descriptions[0]['module_id']
        if groups:
            try:
                group = _resolve_group(descriptions, groups[0])
            except Http404:
                if not invalid_draft or request.method == 'POST' and request.POST.get('action') != 'discard':
                    raise

        try:
            retirement = _retirement_preview(request, store) if request.method == 'GET' else None
            if request.method == 'POST':
                if query.get('action') == 'insert-section':
                    if invalid_draft or not groups or request.FILES or any(
                        key not in {'group', 'action', 'yaml_text', 'csrfmiddlewaretoken'} or len(values) != 1
                        for key, values in query.lists()
                    ):
                        return JsonResponse({'error': gettext('请刷新页面后再添加配置段。')}, status=400)
                    try:
                        plan = section_insertions(query.get('yaml_text', ''), _yaml_scope(descriptions, group, 'yaml'))
                    except ConfigYamlError as error:
                        return JsonResponse({'error': error_message(error)}, status=400)
                    return JsonResponse(plan)
                return _submit(request, store, baseline, state, group, descriptions)
            return _render_settings(request, store, baseline, state, group, status=409 if invalid_draft else 200,
                                    selected_version=_version_selection(request), retirement=retirement)
        except store.ConfigStoreDestinationError:
            return _render_settings(request, store, baseline, state, group, status=409, error=_DESTINATION_CONFLICT)
        except store.ConfigStoreConflict:
            state = store.get_editor_state(request.user)
            return _render_settings(request, store, baseline, state, group, status=409, error=_CONFLICT)
        except RestartPreflightError as error:
            return _render_settings(request, store, baseline, state, group, status=error.status, error=str(error))
        except ConfigurationError as error:
            if request.method == 'GET':
                return _render_settings(request, store, baseline, state, group, status=409, error=_BASELINE_CONFLICT)
            return _render_settings(request, store, baseline, state, group, status=400,
                                    error=_validation_message(error, descriptions))
    except store.ConfigStoreAccessError:
        return HttpResponseForbidden(gettext('当前账号无法管理配置。'))
    except store.ConfigStoreDestinationError:
        return render(request, _TEMPLATE, {'error': _DESTINATION_CONFLICT}, status=409)
    except ConfigurationError:
        return render(request, _TEMPLATE, {'error': _BASELINE_CONFLICT}, status=409)
    except (store.ConfigStoreIntegrityError, AuditPersistenceError, DatabaseError, RuntimeError, OSError, RedisError):
        return render(request, _TEMPLATE, {'error': _UNAVAILABLE}, status=503)
