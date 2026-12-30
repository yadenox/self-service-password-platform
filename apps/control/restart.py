"""Validate and audit restart requests before handing them to the local agent."""

import json
import os
import re
import socket
from time import monotonic
from uuid import uuid4

from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, transaction

from apps.control import config_store
from apps.control.audit_models import AuditEvent
from apps.control.directory_login import directory_console_roles
from apps.control.directory_roles import is_directory_user
from apps.control.permissions import roles_for
from utils.audit_logger import AuditPersistenceError
from utils.config.managed_runtime import _validate_revision, get_managed_runtime_version, managed_config_enabled


_DEFAULT_SOCKET = '/run/sspp-restart/control.sock'
_TIMEOUT = 1.0
_MAX_LINE = 1024
_MAX_VERSION = 2**63 - 1
_REQUEST_ID = re.compile(r'[0-9a-f]{32}')
_FIELDS = {'state', 'id', 'version', 'mode', 'reason'}
_TASK_STATES = ('accepted', 'restarting', 'checking', 'ready')
_STATES = ('idle', 'failed', 'busy', 'unavailable', *_TASK_STATES)
_MODES = ('', 'compose', 'systemd')
_AGENT_REASONS = (
    '', 'in_progress', 'rate_limited', 'id_conflict', 'invalid_request', 'request_too_large', 'request_timeout',
    'server_busy', 'shutting_down', 'preflight_failed', 'preflight_timeout', 'restart_failed', 'restart_timeout',
    'health_failed', 'health_timeout', 'finish_failed', 'finish_timeout', 'agent_error', 'interrupted',
    'state_unavailable',
)
_REQUEST_OPERATION = 'managed_config_restart_request'
_FINISH_OPERATION = 'managed_config_restart_finish'


class RestartRejected(Exception):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def _result(state, reason, *, version=0, request_id=''):
    return {'state': state, 'reason': reason, 'version': version, 'id': request_id, 'mode': ''}


def _valid_version(version):
    return type(version) is int and 0 < version <= _MAX_VERSION


def _valid_id(request_id):
    return isinstance(request_id, str) and _REQUEST_ID.fullmatch(request_id) is not None


def _set_deadline(client, deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError
    client.settimeout(remaining)


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _read_response(client, deadline, message):
    frame = bytearray()
    while not frame.endswith(b'\n'):
        _set_deadline(client, deadline)
        block = client.recv(_MAX_LINE - len(frame) + 1)
        if not block:
            raise ValueError
        frame.extend(block)
        if len(frame) > _MAX_LINE or b'\n' in frame[:-1]:
            raise ValueError
    response = json.loads(frame.decode('utf-8'), object_pairs_hook=_unique_keys)
    if not isinstance(response, dict) or response.keys() != _FIELDS:
        raise ValueError
    state, request_id, version, mode, reason = (response[field] for field in ('state', 'id', 'version', 'mode', 'reason'))
    if state not in _STATES or mode not in _MODES or reason not in _AGENT_REASONS or type(version) is not int:
        raise ValueError
    if request_id != '' and not (_valid_id(request_id) and _valid_version(version)):
        raise ValueError
    if request_id == '' and (version != 0 or state in _TASK_STATES):
        raise ValueError
    if message['action'] == 'restart' and (
        state == 'idle' or state in _TASK_STATES and (request_id, version) != (message['id'], message['version'])
    ):
        raise ValueError
    return response


def _exchange(message):
    path = os.environ.get('SSPP_RESTART_SOCKET') or _DEFAULT_SOCKET
    failure = {'request_id': message.get('id', ''), 'version': message.get('version', 0)}
    if not os.path.isabs(path) or not hasattr(socket, 'AF_UNIX'):
        return _result('unavailable', 'socket_unavailable', **failure)
    deadline = monotonic() + _TIMEOUT
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            _set_deadline(client, deadline)
            client.connect(path)
            _set_deadline(client, deadline)
            client.sendall(json.dumps(message, separators=(',', ':')).encode('ascii') + b'\n')
            return _read_response(client, deadline, message)
    except TimeoutError:
        return _result('unavailable', 'timeout', **failure)
    except OSError:
        return _result('unavailable', 'socket_unavailable', **failure)
    except (ValueError, RecursionError):
        return _result('unavailable', 'invalid_response', **failure)


def status():
    """Read the local agent status without creating a restart request."""
    return _exchange({'action': 'status'})


def _require_managed_target(version):
    if not managed_config_enabled():
        raise RestartRejected('forbidden')
    if not _valid_version(version):
        raise RestartRejected('version_conflict')


def _require_current(version):
    if config_store.get_published_version() != version:
        raise RestartRejected('version_conflict')


def _require_pending(version):
    if (get_managed_runtime_version() or 0) >= version:
        raise RestartRejected('nothing_pending')


def _require_actor(request):
    actor = request.user
    directory_session = getattr(request, 'console_is_directory', False)
    if directory_session or is_directory_user(actor):
        roles = directory_console_roles(request, actor) if directory_session else None
        system = roles is not None and roles[0]
    else:
        system = roles_for(actor)[0]
    if not system:
        raise RestartRejected('forbidden')
    return actor


def preflight(version):
    """Verify the current target and the exact runtime configuration without contacting the agent."""
    _require_managed_target(version)
    try:
        published = config_store.get_published_configuration()
        if published is None or published.version != version:
            raise RestartRejected('version_conflict')
        _validate_revision(published)
        _require_current(version)
    except DatabaseError:
        raise RestartRejected('storage_unavailable') from None
    except (config_store.ConfigStoreError, ImproperlyConfigured):
        raise RestartRejected('invalid_config') from None


def _audit_request(actor, version, request_id):
    try:
        # The agent may start another process that must be able to read this record.
        with transaction.atomic(durable=True):
            config_store._audit(
                _REQUEST_OPERATION, config_store._actor_id(actor), version=version,
                request_id=request_id, status='requested',
            )
    except (AuditPersistenceError, DatabaseError, RuntimeError):
        raise RestartRejected('audit_failed') from None


def request_restart(request, expected_version):
    """Authorize, preflight, and submit one request to the agent."""
    request_id = ''
    try:
        actor = _require_actor(request)
        _require_managed_target(expected_version)
        _require_pending(expected_version)
        preflight(expected_version)
        request_id = uuid4().hex
        _audit_request(actor, expected_version, request_id)
        with transaction.atomic():
            config_store._lock_writes()
            _require_current(expected_version)
            _require_pending(expected_version)
            return _exchange({'action': 'restart', 'id': request_id, 'version': expected_version})
    except RestartRejected as error:
        reason = error.reason
    except DatabaseError:
        reason = 'storage_unavailable'
    version = expected_version if _valid_version(expected_version) else 0
    return _result('failed', reason, version=version, request_id=request_id)


def finish(version, request_id, outcome):
    """Record the agent outcome for one audited request, without modifying configuration."""
    _require_managed_target(version)
    if not _valid_id(request_id) or outcome not in ('succeeded', 'failed'):
        raise RestartRejected('invalid_request')
    status_value = 'success' if outcome == 'succeeded' else 'failure'
    try:
        with transaction.atomic():
            config_store._lock_writes()
            _require_current(version)
            events = AuditEvent.objects.filter(kind='admin', realm='', data__version=version, data__request_id=request_id)
            original = events.filter(data__operation=_REQUEST_OPERATION, data__status='requested').first()
            if original is None:
                raise RestartRejected('unknown_request')
            recorded = events.filter(data__operation=_FINISH_OPERATION).first()
            if recorded is not None:
                if recorded.data.get('status') != status_value:
                    raise RestartRejected('result_conflict')
                return
            config_store._audit(
                _FINISH_OPERATION, original.actor_id, request_id=request_id, version=version, status=status_value,
            )
    except DatabaseError:
        raise RestartRejected('storage_unavailable') from None
    except AuditPersistenceError:
        raise RestartRejected('audit_failed') from None
