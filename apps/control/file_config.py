"""Edit the deployment file itself. Only the host service writes or restarts."""
import difflib
import hashlib
import json
import os
import socket

from django.conf import settings as django_settings
from django.core import signing
from django.http import HttpResponseForbidden, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables

from utils.audit_logger import AuditPersistenceError
from utils.config import get_config
from utils.config.config_manager import ConfigManager, ConfigurationError, _replace_env_vars
from utils.config.django_runtime import build_runtime_settings
from utils.config.file_transitions import validate_file_transition
from utils.config.managed import _MISSING, _get, describe_managed_fields
from .config_documents import document_tools, section_insertions
from .config_reference import validation_hint
from .config_store import _actor_id, _audit
from .config_yaml import ConfigYamlError, load_yaml_mapping
from .permissions import require_recent_console_mfa
from .presentation import error_message

LIMIT = 512 * 1024
SALT = 'sspp.file-config.preview'
ERRORS = {
    'busy': gettext_lazy('正在应用配置，请稍后刷新。'),
    'conflict': gettext_lazy('配置文件已被修改，请重新加载后再编辑。'),
    'unavailable': gettext_lazy('配置文件代理不可用，请检查服务状态和文件权限。'),
}


class FileError(Exception):
    pass


class FileValidationError(ConfigYamlError):
    def __init__(self, message, *, field, missing):
        super().__init__(message)
        self.field = field
        self.missing = missing


@sensitive_variables()
def exchange(action, **params):
    try:
        frame = json.dumps(dict(action=action, **params), ensure_ascii=False).encode() + b'\n'
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(6)
            client.connect(os.environ['SSPP_RESTART_SOCKET'])
            client.sendall(frame)
            with client.makefile('rb') as stream:
                response = stream.readline(4 * LIMIT + 1)
        result = json.loads(response)
        if 'error' in result:
            raise FileError(result['error'])
        if not isinstance(result, dict) or 'reason' in result:
            raise FileError('unavailable')
        return result
    except (OSError, ValueError, KeyError, TypeError):
        raise FileError('unavailable') from None


@sensitive_variables()
def validate(source, fields=()):
    raw = load_yaml_mapping(source, max_bytes=LIMIT)
    if not raw:
        raise ConfigYamlError('不能清空配置文件。')
    candidate = ConfigManager()
    candidate._config = _replace_env_vars(raw, os.environ)
    try:
        candidate.validate()
        settings = build_runtime_settings(candidate, os.environ)
    except ConfigurationError as error:
        value = _get(raw, error.field)
        missing = value is _MISSING or value is None or isinstance(value, str) and not value.strip()
        raise FileValidationError(validation_hint(source, error, fields), field=error.field, missing=missing) from None
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError, OverflowError):
        raise ConfigYamlError('请检查配置类型、字段及文件路径。') from None
    if not settings['CONTROL_ENABLED']:
        raise ConfigYamlError('关闭管理台会失去文件回档入口，请从部署端执行。')


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def normalize(text):
    return text.replace('\r\n', '\n').replace('\r', '\n')


def submitted_text(post, current):
    # HTML form submissions convert newlines to CRLF. Keep the original convention.
    text = normalize(post['yaml_text'])
    if text == normalize(current):
        return current
    if '\r\n' in current and '\n' not in current.replace('\r\n', ''):
        return text.replace('\n', '\r\n')
    return text


def diff(before, after):
    # Keep final newline changes visible without allowing quadratic work on large input.
    left, right = before.split('\n'), after.split('\n')
    if len(left) + len(right) > 20000:
        raise ConfigYamlError(gettext('行数过多，请在部署端比较文件。'))
    return '\n'.join(difflib.unified_diff(left, right, fromfile=gettext('当前文件'), tofile=gettext('待应用'), lineterm=''))


@never_cache
@sensitive_variables()
def settings_editor(request):
    modes = request.GET.getlist('mode')
    form_mode = 'form' in modes
    form_api = form_mode and (request.method == 'POST' or any(
        key in request.GET for key in ('document', 'csrf', 'status')
    ))
    if (form_mode and modes != ['form']) or (not form_mode and (
        'document' in request.GET or request.method == 'POST' and request.content_type == 'application/json'
    )):
        return JsonResponse({'code': 'invalid', 'error': gettext('请核对提交的内容。')}, status=400)
    if not request.console_mfa_required:
        message = gettext('请先启用控制台多因素验证。')
        if form_api:
            return JsonResponse({'code': 'reauth_required', 'error': message}, status=403)
        return HttpResponseForbidden(message)
    blocked = require_recent_console_mfa(request)
    if blocked is not None:
        if form_api:
            return JsonResponse({'code': 'reauth_required', 'error': gettext('需要重新验证身份')}, status=403)
        return blocked
    if not form_mode and not getattr(django_settings, 'SSPP_FILE_CONFIG_WRITE', False):
        if request.method != 'GET' or any(key in request.GET for key in ('csrf', 'status')):
            return JsonResponse({'code': 'read_only', 'error': gettext('当前配置只能查看。')}, status=403)
        return redirect(reverse('console_settings') + '?mode=form')
    if request.method == 'GET' and request.GET.get('csrf') == '1':
        return JsonResponse({'actor': str(request.user.pk), 'token': get_token(request)})
    if form_mode:
        from .schema_editor import settings_editor as form_editor

        return form_editor(request)
    context = {'realms': get_config().realm_names(), 'actor': str(request.user.pk)}
    post = request.POST
    action = post.get('action') if request.method == 'POST' else 'read'
    status = 200
    try:
        if request.FILES or any(len(values) != 1 for _, values in post.lists()):
            raise ConfigYamlError(gettext('请核对提交的内容。'))
        if request.method == 'GET' and request.GET.get('status') == '1':
            job = exchange('status')
            return JsonResponse({'state': job['state'], 'id': job.get('id', '')})
        rows = describe_managed_fields(get_config())
        if action == 'insert-section':
            fields = [row for row in rows if row['module_id'] == post.get('group')]
            if not fields:
                raise ConfigYamlError(gettext('找不到配置段。'))
            return JsonResponse(section_insertions(post.get('yaml_text', ''), fields, native=True))
        current = exchange('read')
        source = current['text']
        revision = current['revision']
        context.update(current, document_tools=document_tools(rows, native=True),
                       in_progress=current['job']['state'] in ('applying', 'recovering'),
                       pending=normalize(source) != normalize(getattr(get_config(), '_yaml_source', '')))
        if request.method == 'GET':
            return render(request, 'control/file_config.html', context)
        name = post.get('backup', '')
        restoring = action == 'history' or (action == 'apply' and bool(name))
        candidate = None
        # Keep the submitted document visible even when the revision check fails.
        if action in ('check', 'preview', 'apply') and not restoring and 'yaml_text' in post:
            candidate = submitted_text(post, source)
            context.update(text=candidate, unsaved=candidate != source)
            if context['in_progress']:
                raise FileError('busy')
        if post.get('revision') != revision:
            raise FileError('conflict')
        actor = _actor_id(request.user)
        metadata = {'actor': str(request.user.get_username())[:150], 'note': post.get('note', '').strip()[:100]}
        if action == 'backup':
            _audit('config_file_backup', actor, status='requested')
            exchange('backup', revision=revision, **metadata)
            context.update(exchange('read'), notice=gettext('已备份当前文件。'))
        elif action in ('check', 'preview', 'history', 'apply'):
            if restoring:
                candidate = exchange('history', name=name)['text']
                context['backup'] = name
            elif candidate is None:
                raise ConfigYamlError(gettext('未提交 YAML。'))
            validate_file_transition(source, candidate, restoring=restoring)
            validate(candidate, rows)
            if action == 'check':
                context['notice'] = gettext('YAML 结构和应用启动配置校验通过。尚未写入文件。')
            else:
                proof = [str(request.user.pk), revision, digest(candidate), name]
                if action == 'apply':
                    if signing.loads(post.get('proof', ''), salt=SALT, max_age=600) != proof:
                        raise signing.BadSignature
                    _audit('config_file_restore' if name else 'config_file_apply', actor,
                           status='requested', backup=name)
                    job = exchange('apply', revision=revision, text=candidate, **metadata)
                    context.update(job=job, submitted=True)
                else:
                    context.update(comparison=diff(source, candidate), preview=True,
                                   proof=signing.dumps(proof, salt=SALT))
        else:
            raise ConfigYamlError(gettext('请核对操作。'))
    except ConfigYamlError as exc:
        if action == 'insert-section':
            return JsonResponse({'error': error_message(exc)}, status=400)
        status, context['error'] = 400, error_message(exc)
    except signing.BadSignature:
        status, context['error'] = 409, gettext('预览已失效或内容已改变，请重新预览。')
    except FileError as exc:
        status = 409 if str(exc) in ('busy', 'conflict') else 503
        context['error'] = ERRORS.get(str(exc), ERRORS['unavailable'])
        if status == 409 and context.get('unsaved'):
            reason = gettext('其他配置正在应用或恢复。请稍后再试。') if str(exc) == 'busy' else gettext('配置文件已被修改。')
            context['error'] = reason + gettext('你的修改仍在编辑器中，尚未保存。请重新预览差异，核对其他人的修改后再应用。')
    except AuditPersistenceError:
        status, context['error'] = 503, gettext('无法记录操作，本次未提交。')
    if action in ('check', 'preview', 'apply') and request.headers.get('Accept') == 'application/json':
        # The editor keeps the original text in memory. Never send a second copy in JSON.
        result = {key: str(context[key]) for key in ('revision', 'notice', 'error') if key in context}
        if context.get('preview'):
            result['preview'] = render_to_string('control/file_preview.html', context)
        if context.get('submitted'):
            result['job'] = context['job']['id']
        return JsonResponse(result, status=status)
    return render(request, 'control/file_config.html', context, status=status)
