import base64
import json
import os
import re
from dataclasses import dataclass, field
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.db import DatabaseError, transaction
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from apps.control.audit_models import AuditEvent
from apps.control.config_models import ManagedConfigDraft, ManagedConfigLock, ManagedConfigVersion
from apps.control.permissions import roles_for
from utils.audit_logger import AuditPersistenceError, _identity_digest
from utils.config.config_manager import ConfigurationError
from utils.config.login import validate_login_transition


SECRET_MASK = "********"
_FIELD_PATH = re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\Z")
_CREDENTIAL_DESTINATIONS = {
    "ldap": ("host", "port", "read_hosts", "login_user", "type", "domain", "base_dn", "use_ssl",
             "ad.authentication", "openldap.authentication"),
    "notifications.email": ("host", "port", "host_user", "use_ssl", "use_tls"),
}


class ConfigStoreError(Exception):
    pass


class ConfigStoreAccessError(ConfigStoreError):
    pass


class ConfigStoreConflict(ConfigStoreError):
    pass


class ConfigStoreIntegrityError(ConfigStoreError):
    pass


class ConfigStoreDestinationError(ConfigStoreIntegrityError):
    def __init__(self, message, *, paths=()):
        super().__init__(message)
        self.paths = paths


@dataclass(frozen=True)
class PublishedConfig:
    version: int
    overrides: dict = field(repr=False)


def _fernet():
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None,
        info=b"sspp.control.managed-config.overrides.v1",
    ).derive(settings.SECRET_KEY.encode("utf-8"))
    return Fernet(base64.urlsafe_b64encode(key))


@sensitive_variables()
def _credential_destinations(overrides):
    if not overrides:
        return {}
    managed, baseline = _schema()
    deployed = baseline.to_dict()
    destinations = {}
    effective = None
    schema = {item.path: item for item in managed.managed_fields(baseline)}
    for path, item in schema.items():
        if not item.secret or item.read_only or path not in overrides:
            continue
        if item.credential_targets:
            if effective is None:
                effective = managed.merge_overrides(baseline, overrides).to_dict()
            identities = [
                (target, managed.extension_target_value(deployed, target, schema),
                 managed.extension_target_value(effective, target, schema))
                for target in item.credential_targets
            ]
            if not item.allow_default_target and not any(value not in (None, "") for _, _, value in identities):
                raise ConfigurationError(path, "请先设置扩展凭据的使用目标。")
        else:
            scope = path.rsplit(".", 1)[0]
            section = scope.split(".", 2)[2] if scope.startswith("realms.") else scope
            keys = _CREDENTIAL_DESTINATIONS.get(section)
            if keys is None:
                raise ConfigurationError("managed_config", "凭据配置项缺少投递目标校验。")
            targets = [f"{scope}.{name}" for name in keys if f"{scope}.{name}" != path]
            values = [(target, baseline._lookup(deployed, target.split("."), None)) for target in targets]
            identities = [(target, value, overrides.get(target, value)) for target, value in values]
        destinations[path] = salted_hmac(
            "sspp.control.managed-config.destination.v1",
            json.dumps(identities, ensure_ascii=True, sort_keys=True), algorithm="sha256",
        ).hexdigest()
    return destinations


@sensitive_variables()
def _encrypt(binding, overrides, documents=None):
    data = json.dumps(
        [binding, overrides, _credential_destinations(overrides)] + ([documents] if documents else []),
        ensure_ascii=True, allow_nan=False,
    ).encode("utf-8")
    return _fernet().encrypt(data).decode("ascii")


@sensitive_variables()
def _open_payload(binding, ciphertext):
    try:
        payload = json.loads(_fernet().decrypt(ciphertext.encode("ascii")))
        if not isinstance(payload, list) or len(payload) not in (3, 4):
            raise ValueError
        stored_binding, overrides, destinations = payload[:3]
        documents = payload[3] if len(payload) == 4 else {}
        if not isinstance(documents, dict) or not all(isinstance(v, str) for v in documents.values()):
            raise ValueError
    except (InvalidToken, ValueError, TypeError):
        raise ConfigStoreIntegrityError("无法验证配置版本。") from None
    if stored_binding != binding or not isinstance(overrides, dict) or not isinstance(destinations, dict):
        raise ConfigStoreIntegrityError("无法验证配置版本。")
    return overrides, destinations, documents


def _open_overrides(binding, ciphertext):
    return _open_payload(binding, ciphertext)[:2]


def _documents(record):
    if record is None:
        return {}
    binding = _draft_binding(record) if isinstance(record, ManagedConfigDraft) else _version_binding(record)
    return _open_payload(binding, record.encrypted_overrides)[2]


@sensitive_variables()
def check_stored_secrets(actor, text, baseline, descriptions, supplied):
    from .config_documents import check_comments

    _require_actor(actor)
    if '#' not in text:
        return
    paths = [row['path'] for row in descriptions if row['secret']]
    active = _version_overrides(_latest())
    draft = ManagedConfigDraft.objects.filter(user=actor).first()
    pending = _decrypt(_draft_binding(draft), draft.encrypted_overrides) if draft else {}
    values = (config.get(path) for path in paths for config in (active, pending, baseline, supplied))
    check_comments(text, baseline, values)


def document_changes(actor, previous, proposed):
    _require_actor(actor)
    old = _documents(_known_version(previous))
    new = _documents(_known_version(proposed))
    return old != new


@sensitive_variables()
def _check_credential_destinations(overrides, destinations):
    current = _credential_destinations(overrides)
    if destinations != current:
        paths = sorted(path for path in destinations.keys() | current.keys() if destinations.get(path) != current.get(path))
        raise ConfigStoreDestinationError("部署配置中的凭据使用目标已有变更。", paths=paths)


@sensitive_variables()
def _decrypt(binding, ciphertext):
    overrides, destinations = _open_overrides(binding, ciphertext)
    _check_credential_destinations(overrides, destinations)
    return overrides


def _draft_binding(draft):
    return ["draft", str(draft.user_id), draft.base_version, str(draft.token)]


def _version_binding(version):
    return ["published", version.version, version.previous_version, version.restored_from, version.actor_id]


def _version_overrides(version):
    return {} if version is None else _decrypt(_version_binding(version), version.encrypted_overrides)


def _latest():
    return ManagedConfigVersion.objects.first()


def get_published_version():
    """Read the head revision without decrypting it, including in rescue mode."""
    return ManagedConfigVersion.objects.values_list("version", flat=True).first() or 0


def get_published_configuration():
    """Return decrypted overrides for trusted startup code."""
    version = _latest()
    if version is not None:
        return PublishedConfig(version.version, _version_overrides(version))
    return None


def _require_managed():
    from utils.config.managed_runtime import managed_config_enabled

    if not getattr(settings, "CONTROL_ENABLED", False) or not managed_config_enabled():
        raise ConfigStoreAccessError("托管配置未启用。")


def _require_actor(actor):
    _require_managed()
    if not roles_for(actor)[0]:
        raise ConfigStoreAccessError("当前账号没有管理配置的权限。")


def _schema():
    from utils.config import managed
    from utils.config.managed_runtime import get_yaml_baseline

    baseline = get_yaml_baseline()
    return managed, baseline


def _masked(overrides, fields):
    return {
        path: SECRET_MASK if fields[path].secret else value
        for path, value in overrides.items() if path in fields and not fields[path].read_only
    }


def draft_issue(message, path=None):
    """Describe an authenticated configuration path without including any value."""
    if isinstance(path, str) and len(path) <= 255 and _FIELD_PATH.fullmatch(path):
        return {"message": message, "path": path}
    return {"message": message}


@sensitive_variables()
def _draft_state(draft, fields):
    if draft is None:
        return None
    from utils.config.managed import _valid

    state = {"base_version": draft.base_version, "token": str(draft.token)}
    issues = []
    try:
        overrides, destinations = _open_overrides(_draft_binding(draft), draft.encrypted_overrides)
        for path, value in sorted(overrides.items()):
            item = fields.get(path)
            if item is None or item.read_only:
                issues.append(draft_issue("当前版本已不接收此字段的托管覆盖。", path))
            elif not _valid(item, value):
                issues.append(draft_issue("草稿中的配置不符合当前字段的类型或取值要求。", path))
        if not issues:
            _check_credential_destinations(overrides, destinations)
            return {**state, "overrides": _masked(overrides, fields)}
    except ConfigStoreDestinationError as error:
        issues.extend(draft_issue("凭据的使用目标与保存草稿时不一致。", path) for path in error.paths or (None,))
    except ConfigStoreIntegrityError:
        issues.append(draft_issue("无法验证此草稿的完整性。"))
    except ConfigurationError as error:
        path = error.field if error.field in fields else None
        issues.append(draft_issue("草稿无法通过当前配置校验。", path))
    return {**state, "overrides": {}, "invalid": True, "checks": issues}


@sensitive_variables()
def _editor_state(active, draft, fields):
    from utils.config.managed_runtime import get_managed_runtime_version

    overrides = _version_overrides(active)
    draft_state = _draft_state(draft, fields)
    active_docs = _documents(active)
    docs = _documents(draft) if draft_state and not draft_state.get('invalid') else active_docs
    running = get_managed_runtime_version() or 0
    equivalent = False
    if active and running < active.version:
        try:
            previous = _known_version(running)
            from utils.config.managed import same_config_value

            # A rollback can restore both the settings and the original document.
            equivalent = same_config_value(overrides, _version_overrides(previous))
        except ConfigStoreError:
            pass
    return {
        "active_version": active.version if active is not None else 0,
        "active_source": "managed" if overrides else "yaml",
        "runtime_version": get_managed_runtime_version(),
        "active_overrides": _masked(overrides, fields),
        "draft": draft_state,
        "documents": docs,
        "active_documents": active_docs,
        "same_runtime_settings": equivalent,
    }


def get_editor_state(actor):
    _require_actor(actor)
    managed, baseline = _schema()
    fields = {item.path: item for item in managed.managed_fields(baseline)}
    return _editor_state(_latest(), ManagedConfigDraft.objects.filter(user=actor).first(), fields)


def _lock_writes():
    # The first statement is a write on SQLite, where SELECT FOR UPDATE has no effect.
    ManagedConfigLock.objects.bulk_create([ManagedConfigLock(pk=1)], ignore_conflicts=True)
    ManagedConfigLock.objects.select_for_update().get(pk=1)


def _check_version(expected, actual):
    if type(expected) is not int or expected != actual:
        raise ConfigStoreConflict("当前发布版本已有变更，请刷新后重试。")


def _check_draft(draft, token):
    if token != (None if draft is None else str(draft.token)):
        raise ConfigStoreConflict("草稿已有变更，请刷新后重试。")


def _check_draft_base(draft, base_version):
    if draft is not None and draft.base_version != base_version:
        raise ConfigStoreConflict("草稿基于旧版本。请撤回草稿，再从当前版本开始编辑。")


@sensitive_variables()
def _candidate(actor, changes, expected_version, draft_token, remove, managed, baseline):
    active = _latest()
    base_version = active.version if active is not None else 0
    _check_version(expected_version, base_version)
    draft = ManagedConfigDraft.objects.filter(user=actor).first()
    _check_draft(draft, draft_token)
    _check_draft_base(draft, base_version)
    fields = {item.path: item for item in managed.managed_fields(baseline)}
    if not isinstance(changes, dict) or not isinstance(remove, (tuple, list, set, frozenset)):
        raise ConfigurationError("managed_config", "配置变更格式无效。")
    for path in (*changes, *remove):
        if not isinstance(path, str) or path not in fields or fields[path].read_only:
            raise ConfigurationError("managed_config", "配置项不在可编辑范围内。")
    if changes.keys() & set(remove):
        raise ConfigurationError("managed_config", "同一配置项不能同时修改和恢复。")

    current = _version_overrides(active)
    overrides = current.copy() if draft is None else _decrypt(_draft_binding(draft), draft.encrypted_overrides)
    previous = overrides.copy()
    for path in remove:
        overrides.pop(path, None)
    for path, value in changes.items():
        if not fields[path].secret or value != SECRET_MASK:
            overrides[path] = value
    managed.preserve_directory_login(baseline, previous, overrides, changes, remove, fields)
    candidate, _ = managed.validate_overrides(baseline, overrides, os.environ)
    if candidate.has_realms:
        validate_login_transition(managed.merge_overrides(baseline, current), candidate)
    from utils.config.directory_targets import validate_directory_target_transition

    managed.validate_transport_transition(baseline, current, overrides)
    validate_directory_target_transition(baseline, current, overrides)
    if previous != current:
        managed.validate_transport_transition(baseline, previous, overrides)
        validate_directory_target_transition(baseline, previous, overrides)
    old_destinations = _credential_destinations(previous)
    for path, destination in _credential_destinations(overrides).items():
        if path in previous and previous[path] == overrides[path] and old_destinations[path] != destination:
            raise ConfigurationError(path, "凭据使用目标已有变更，请同时替换凭据或恢复为部署配置。")
    return active, draft, fields, current, overrides


@sensitive_variables()
def preview_draft(actor, changes, *, expected_version, draft_token=None, remove=()):
    _require_actor(actor)
    managed, baseline = _schema()
    _, _, fields, current, overrides = _candidate(
        actor, changes, expected_version, draft_token, remove, managed, baseline,
    )
    diff = managed.safe_diff(baseline, current, overrides)
    callbacks = []
    if any(
        row['path'] in ('auth.provider', 'auth.providers', 'oauth.home_url', 'oauth.redirect_url_prefix')
        or (row['path'].startswith('realms.') and row['path'].endswith('.providers'))
        for row in diff
    ):
        callbacks = _oauth_callback_changes(
            managed.merge_overrides(baseline, current), managed.merge_overrides(baseline, overrides),
        )
    return {"overrides": _masked(overrides, fields), "diff": diff, "oauth_callback_changes": callbacks}


preview = preview_draft


def _oauth_callback_changes(current, candidate):
    from apps.password_manager.oauth_entry import callback_changes, callback_urls
    from utils.config.django_runtime import _public_origin
    from utils.config.realms import use_realm

    production = os.environ.get('APP_ENV') != 'dev'
    current_origin = _public_origin(current, production)
    candidate_origin = _public_origin(candidate, production)
    current_path = current.get('oauth.redirect_url_prefix', '/resetPassword')
    candidate_path = candidate.get('oauth.redirect_url_prefix', '/resetPassword')
    realms = candidate.realm_names()
    rows = []
    for realm in realms:
        with use_realm(realm, config=candidate):
            before = callback_urls(current_origin, current_path, realm, len(realms), current.enabled_providers())
            after = callback_urls(candidate_origin, candidate_path, realm, len(realms), candidate.enabled_providers())
            rows.extend(callback_changes(before, after, realm=candidate.realm_label(realm)))
    return rows


def _actor_id(actor):
    subject = "local-rescue-cli" if actor is None else f"console-user:{actor.pk}"
    return _identity_digest("", "operator", subject)


def _audit(operation, actor_id, **metadata):
    try:
        AuditEvent.objects.create(
            event_id=uuid4(), realm="", kind="admin", actor_id=actor_id,
            data={"operation": operation, "status": "success", **metadata},
        )
    except DatabaseError:
        raise AuditPersistenceError("无法记录配置审计。") from None


@sensitive_variables()
def save_draft(actor, changes, *, expected_version, draft_token=None, remove=(), documents=None):
    _require_actor(actor)
    managed, baseline = _schema()
    with transaction.atomic():
        _lock_writes()
        active, draft, fields, _, overrides = _candidate(
            actor, changes, expected_version, draft_token, remove, managed, baseline,
        )
        if documents is None:
            documents = _documents(draft or active)
        if sum(len(text.encode('utf-8')) for text in documents.values()) > 512 * 1024:
            raise ConfigurationError('managed_config', '配置文本超过 512 KiB，请精简注释。')
        if draft is None:
            draft = ManagedConfigDraft(user=actor, base_version=expected_version)
        else:
            draft.token = uuid4()
        draft.encrypted_overrides = _encrypt(_draft_binding(draft), overrides, documents)
        draft.save()
        _audit("managed_config_save_draft", _actor_id(actor), base_version=expected_version)
        return _editor_state(active, draft, fields)


def discard_draft(actor, *, draft_token):
    _require_actor(actor)
    with transaction.atomic():
        _lock_writes()
        draft = ManagedConfigDraft.objects.filter(user=actor).first()
        _check_draft(draft, draft_token)
        if draft is not None:
            draft.delete()
            _audit("managed_config_discard_draft", _actor_id(actor), base_version=draft.base_version)


@sensitive_variables()
def _create_version(previous, overrides, actor, *, restored_from=None, module_change=None, documents=None):
    actor_id = _actor_id(actor)
    version = ManagedConfigVersion(
        version=previous + 1, previous_version=previous, restored_from=restored_from, actor_id=actor_id,
    )
    if documents is None:
        documents = _documents(_known_version(previous if restored_from is None else restored_from))
    version.encrypted_overrides = _encrypt(_version_binding(version), overrides, documents)
    version.save(force_insert=True)
    operation = "managed_config_publish" if restored_from is None else "managed_config_rollback"
    metadata = {}
    if module_change is not None:
        operation, metadata["module"] = module_change
    _audit(
        operation, actor_id, version=version.version, previous_version=previous,
        restored_from=restored_from, source="local_cli" if actor is None else "console", **metadata,
    )
    return version.version


@sensitive_variables()
def publish(actor, *, expected_version, draft_token, before_write=None):
    _require_actor(actor)
    managed, baseline = _schema()
    with transaction.atomic():
        _lock_writes()
        active, draft, _, _, overrides = _candidate(
            actor, {}, expected_version, draft_token, (), managed, baseline,
        )
        if draft is None:
            raise ConfigStoreConflict("请先保存需要发布的草稿。")
        if before_write is not None:
            before_write()
        version = _create_version(active.version if active is not None else 0, overrides, actor,
                                  documents=_documents(draft))
        draft.delete()
        return version


def _known_version(version):
    if type(version) is int and version == 0:
        return None
    if type(version) is int and 0 < version <= (1 << 63) - 1:
        record = ManagedConfigVersion.objects.filter(pk=version).first()
        if record is not None:
            return record
    raise ConfigStoreConflict("找不到指定的配置版本。")


@sensitive_variables()
def _rollback(actor, target_version, expected_version, before_write=None):
    managed, baseline = _schema()
    with transaction.atomic():
        _lock_writes()
        current = get_published_version()
        _check_version(expected_version, current)
        overrides = _version_overrides(_known_version(target_version))
        candidate, _ = managed.validate_overrides(baseline, overrides, os.environ)
        if candidate.has_realms:
            try:
                previous = managed.merge_overrides(baseline, _version_overrides(_latest()))
            except (ConfigStoreIntegrityError, ConfigurationError):
                if actor is not None:
                    raise
                # Offline rescue must remain possible when the published revision cannot be read.
                previous = baseline
            validate_login_transition(previous, candidate)
        if before_write is not None:
            before_write()
        return _create_version(current, overrides, actor, restored_from=target_version)


def rollback(actor, target_version, *, expected_version, before_write=None):
    _require_actor(actor)
    return _rollback(actor, target_version, expected_version, before_write)


def rescue_rollback(target_version, *, expected_version):
    _require_managed()
    return _rollback(None, target_version, expected_version)


def history(actor):
    _require_actor(actor)
    return list(ManagedConfigVersion.objects.values(
        "version", "previous_version", "restored_from", "actor_id", "created_at",
    )[:50])


@sensitive_variables()
def diff(actor, from_version, to_version):
    _require_actor(actor)
    managed, baseline = _schema()
    previous = _version_overrides(_known_version(from_version))
    proposed = _version_overrides(_known_version(to_version))
    return managed.safe_diff(baseline, previous, proposed)


@sensitive_variables()
def draft_candidate(actor, *, expected_version, draft_token):
    """Validate a private saved draft and return its detached configuration for internal checks."""
    _require_actor(actor)
    _check_version(expected_version, get_published_version())
    draft = ManagedConfigDraft.objects.filter(user=actor).first()
    if draft is None:
        raise ConfigStoreConflict("请先保存需要检查的草稿。")
    _check_draft(draft, draft_token)
    _check_draft_base(draft, expected_version)
    managed, baseline = _schema()
    overrides = _decrypt(_draft_binding(draft), draft.encrypted_overrides)
    candidate, _ = managed.validate_overrides(baseline, overrides, os.environ)
    _check_version(expected_version, get_published_version())
    if not ManagedConfigDraft.objects.filter(user=actor, token=draft.token, base_version=expected_version).exists():
        raise ConfigStoreConflict("草稿已有变更，请刷新后重试。")
    return candidate
