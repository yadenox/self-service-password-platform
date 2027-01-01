"""Edit a restricted field projection of native config.yaml."""

import json
import os
import re
import stat

from django.conf import settings
from django.core import signing
from django.core.exceptions import RequestDataTooBig
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext
from django.views.decorators.debug import sensitive_variables

from utils.audit_logger import AuditPersistenceError
from utils.config import get_config
from utils.config.file_transitions import validate_file_transition
from utils.config.managed import _MISSING, _get, same_config_value

from . import file_config
from .config_store import _actor_id, _audit
from .config_yaml import ConfigYamlError, load_yaml_mapping
from .schema_fields import _catalog, describe_schema_fields, validate_schema_changes
from .yaml_patch import patch_yaml


_SALT = 'sspp.file-config.form.preview'
_AGE = 600
_BACKUP_NAME = re.compile(r'config-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})-[0-9a-f]{12}\.yaml')
_STATES = {'idle', 'applying', 'recovering', 'succeeded', 'conflict', 'restored', 'failed'}
_BUSY = {'applying', 'recovering'}


def _failure(code, message, status):
    return JsonResponse({'code': code, 'error': str(message)}, status=status)


def _invalid(errors=()):
    payload = {'code': 'invalid', 'error': gettext('请核对提交的字段和配置值后重试。')}
    if errors:
        payload['errors'] = errors
    return JsonResponse(payload, status=400)


def _json_request(request):
    return request.method == 'POST' or any(key in request.GET for key in ('document', 'csrf', 'status'))


def _mac(purpose, text):
    return salted_hmac(f'{_SALT}.{purpose}', text, algorithm='sha256').hexdigest()


def _revision(request, revision):
    return _mac('revision', f'{request.user.pk}:{revision}')


def _job(value):
    if not isinstance(value, dict) or not isinstance(value.get('state'), str) or value['state'] not in _STATES:
        raise file_config.FileError('unavailable')
    job_id = value.get('id', '')
    if not isinstance(job_id, str) or (job_id and not re.fullmatch(r'[0-9a-f]{32}', job_id)):
        raise file_config.FileError('unavailable')
    return {'id': job_id, 'state': value['state']}


def _backups(snapshot):
    # The agent's actor and note are free text from earlier operations.
    backups = snapshot.get('backups', [])
    if not isinstance(backups, list):
        raise file_config.FileError('unavailable')
    result = []
    for entry in backups[:20]:
        name = entry.get('name') if isinstance(entry, dict) else None
        match = _BACKUP_NAME.fullmatch(name) if isinstance(name, str) else None
        if match:
            year, month, day, hour, minute, second = match.groups()
            result.append({'name': name, 'time': f'{year}-{month}-{day} {hour}:{minute}:{second}'})
    return result


def _writable():
    return getattr(settings, 'SSPP_FILE_CONFIG_WRITE', False) and bool(os.environ.get('SSPP_RESTART_SOCKET'))


@sensitive_variables()
def _mounted_snapshot():
    try:
        flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0)
        with os.fdopen(os.open(settings.CONFIG_FILE, flags), 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise file_config.FileError('unavailable')
            data = stream.read(file_config.LIMIT + 1)
        if not data or len(data) > file_config.LIMIT:
            raise file_config.FileError('unavailable')
        source = data.decode('utf-8')
    except (AttributeError, OSError, TypeError, UnicodeError):
        raise file_config.FileError('unavailable') from None
    return {'text': source, 'revision': file_config.digest(source), 'job': {'state': 'idle'}}


def _read_snapshot():
    snapshot = file_config.exchange('read')
    if (not isinstance(snapshot.get('text'), str) or not isinstance(snapshot.get('revision'), str)
            or not isinstance(snapshot.get('job'), dict)):
        raise file_config.FileError('unavailable')
    return snapshot


def _view_snapshot():
    if _writable():
        try:
            return _read_snapshot(), False
        except file_config.FileError as error:
            if str(error) != 'unavailable':
                raise
    return _mounted_snapshot(), True


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


@sensitive_variables()
def _request_payload(request):
    if request.content_type != 'application/json':
        raise ValueError
    raw = request.body
    if len(raw) > file_config.LIMIT:
        raise ValueError
    values = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object)
    if not isinstance(values, dict):
        raise ValueError
    action = values.get('action')
    revision = values.get('revision')
    if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{64}', revision):
        raise ValueError
    required = {'action', 'revision'}
    optional = set()
    if action in ('preview', 'apply', 'history'):
        if action == 'history' or 'backup' in values:
            backup = values.get('backup')
            if action == 'preview' or not isinstance(backup, str) or not _BACKUP_NAME.fullmatch(backup):
                raise ValueError
            required.add('backup')
        else:
            if (not isinstance(values.get('changes'), dict) or not isinstance(values.get('remove'), list)
                    or any(not isinstance(path, str) for path in values['remove'])):
                raise ValueError
            required.update(('changes', 'remove'))
        if action == 'apply':
            proof = values.get('proof')
            if not isinstance(proof, str) or len(proof) > 1024:
                raise ValueError
            required.add('proof')
            optional.add('note')
    elif action == 'backup':
        optional.add('note')
    else:
        raise ValueError
    note = values.get('note', '')
    if not required <= values.keys() <= required | optional or not isinstance(note, str) or len(note) > 100:
        raise ValueError
    return values


def _hidden_changes(before, after, reviewed, path=''):
    if path in reviewed or same_config_value(before, after):
        return False
    if isinstance(before, dict) or isinstance(after, dict):
        if (before is not _MISSING and not isinstance(before, dict)
                or after is not _MISSING and not isinstance(after, dict)):
            return True
        old = before if isinstance(before, dict) else {}
        new = after if isinstance(after, dict) else {}
        keys = old.keys() | new.keys()
        return not keys or any(_hidden_changes(old.get(key, _MISSING), new.get(key, _MISSING), reviewed,
                                               f'{path}.{key}' if path else key) for key in keys)
    return True


@sensitive_variables()
def _comparison(source, before, candidate, after, config):
    old = describe_schema_fields(before, config, private_from=after)
    new = describe_schema_fields(after, config, private_from=before)
    old_fields, new_fields = old['uiSchema']['fields'], new['uiSchema']['fields']
    result = []
    reviewed = set()
    for path in dict.fromkeys((*old_fields, *new_fields)):
        old_value, new_value = _get(before, path), _get(after, path)
        if same_config_value(old_value, new_value):
            continue
        old_source = old['sources'].get(path, {})
        new_source = new['sources'].get(path, {})
        secret = any((
            old_fields.get(path, {}).get('secret'), new_fields.get(path, {}).get('secret'),
            old_source.get('redacted'), new_source.get('redacted'),
            old_source.get('source') == 'environment', new_source.get('source') == 'environment',
        ))
        change = {
            'path': path, 'secret': secret,
            'before': bool(old_source.get('configured')) if secret else old['data'].get(path),
            'after': bool(new_source.get('configured')) if secret else new['data'].get(path),
            'before_present': old_value is not _MISSING, 'after_present': new_value is not _MISSING,
        }
        if 'credential_hint' in old_source:
            change['before_credential_hint'] = old_source['credential_hint']
        if 'credential_hint' in new_source:
            change['after_credential_hint'] = new_source['credential_hint']
        for phase, metadata in (('before', old_source), ('after', new_source)):
            if 'reference' in metadata:
                change[f'{phase}_reference'] = metadata['reference']
        result.append(change)
        reviewed.add(path)
    hidden = _hidden_changes(before, after, reviewed) or (not result and source != candidate)
    return result, hidden


@sensitive_variables()
def _submit(request):
    if not _writable():
        return _failure('read_only', gettext('当前配置只能查看。'), 403)
    values = _request_payload(request)
    action = values['action']
    snapshot = _read_snapshot()
    revision = _revision(request, snapshot['revision'])
    if not constant_time_compare(values['revision'], revision):
        raise file_config.FileError('conflict')
    if _job(snapshot['job'])['state'] in _BUSY:
        raise file_config.FileError('busy')
    actor = _actor_id(request.user)
    metadata = {'actor': str(request.user.get_username())[:150], 'note': values.get('note', '').strip()}
    if action == 'backup':
        _audit('config_file_backup', actor, status='requested')
        file_config.exchange('backup', revision=snapshot['revision'], **metadata)
        return JsonResponse({'revision': revision, 'backups': _backups(_read_snapshot()),
                             'notice': gettext('已备份当前文件。')})

    config = get_config()
    source = snapshot['text']
    before = load_yaml_mapping(source, max_bytes=file_config.LIMIT)
    backup = values.get('backup', '')
    if backup:
        candidate = file_config.exchange('history', name=backup).get('text')
        if not isinstance(candidate, str):
            raise file_config.FileError('unavailable')
        mutation = backup
    else:
        changes, remove = validate_schema_changes(before, config, values['changes'], values['remove'])
        mutation = json.dumps([values['changes'], sorted(values['remove'])], sort_keys=True, allow_nan=False)
        candidate = patch_yaml(source, changes, remove=remove)
    proof = [str(request.user.pk), revision, _mac('candidate', candidate), backup, _mac('mutation', mutation)]
    if action == 'apply' and signing.loads(values['proof'], salt=_SALT, max_age=_AGE) != proof:
        raise signing.BadSignature
    validate_file_transition(source, candidate, restoring=bool(backup))
    try:
        file_config.validate(candidate)
    except file_config.FileValidationError as error:
        path = error.field
        if not backup and isinstance(path, str) and path.startswith('sms.'):
            _, catalog = _catalog(before)
            if any(field.path == path and not field.read_only for field in catalog):
                return _invalid([{'path': path, 'code': 'required' if error.missing else 'invalid'}])
        raise
    if action == 'apply':
        _audit('config_file_restore' if backup else 'config_file_apply', actor, status='requested', backup=backup)
        job = file_config.exchange('apply', revision=snapshot['revision'], text=candidate, **metadata)
        return JsonResponse({'revision': revision, 'job': _job(job)['id']})

    after = load_yaml_mapping(candidate, max_bytes=file_config.LIMIT)
    changes, hidden = _comparison(source, before, candidate, after, config)
    return JsonResponse({'revision': revision, 'proof': signing.dumps(proof, salt=_SALT),
                         'diff': changes, 'hidden_changes': hidden})


@sensitive_variables()
def settings_editor(request):
    json_request = _json_request(request)
    try:
        if request.method == 'POST':
            return _submit(request)
        if request.GET.get('status') == '1':
            if not _writable():
                return JsonResponse({'id': '', 'state': 'idle'})
            return JsonResponse(_job(file_config.exchange('status')))
        snapshot, read_only = _view_snapshot()
        envelope = {'revision': _revision(request, snapshot['revision']), 'actor': str(request.user.pk),
                    'read_only': read_only, 'job': _job(snapshot['job']), 'backups': _backups(snapshot),
                    'pending': file_config.normalize(snapshot['text']) !=
                    file_config.normalize(getattr(get_config(), '_yaml_source', ''))}
        if request.GET.get('document') == '1':
            return JsonResponse({**describe_schema_fields(snapshot['text'], get_config()), **envelope})
        if json_request:
            return _invalid()
        return render(request, 'control/schema_form.html', envelope)
    except signing.BadSignature:
        return _failure('preview_invalid', gettext('预览已失效或内容已改变，请重新预览。'), 409)
    except file_config.FileError as error:
        code = str(error)
        status = 409 if code in ('busy', 'conflict') else 503
        message = file_config.ERRORS.get(code, file_config.ERRORS['unavailable'])
        if json_request:
            return _failure(code if status == 409 else 'unavailable', message, status)
        return render(request, 'control/schema_form.html', {'error': message, 'read_only': True}, status=status)
    except AuditPersistenceError:
        return _failure('unavailable', gettext('无法记录操作，本次未提交。'), 503)
    except (ConfigYamlError, ValueError, TypeError, RequestDataTooBig, RecursionError):
        if json_request:
            return _invalid()
        return render(request, 'control/schema_form.html', {'error': gettext('请核对配置文件格式。'),
                                                           'read_only': True}, status=400)
