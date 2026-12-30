import os
import re
from contextlib import contextmanager
from pathlib import Path

from django.db import DatabaseError, connections, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.views.decorators.debug import sensitive_variables

from apps.control import config_store as store
from apps.control.config_models import ManagedConfigDraft, ManagedConfigLock, ManagedConfigVersion
from utils.config import extensions
from utils.config.config_manager import ConfigurationError
from utils.config.managed_runtime import managed_config_enabled
from utils.config.module_registry import _section_reference


_CONFIG_PATH = re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\Z")
_MODULE_ID = re.compile(r"[a-z][a-z0-9_-]*\Z")
_MANAGED_TABLES = {model._meta.db_table for model in (ManagedConfigDraft, ManagedConfigLock, ManagedConfigVersion)}
_ABSENT = object()


@contextmanager
def _read_only_storage(connection):
    """Open file-backed SQLite without creating or recovering the database."""
    database = connection.settings_dict
    if connection.vendor != "sqlite" or connection.connection is not None or connection.is_in_memory_db():
        yield True
        return

    name = database["NAME"]
    path = Path(name).absolute()
    try:
        path.stat()
    except FileNotFoundError:
        yield False
        return
    database["NAME"] = f"{path.as_uri()}?mode=ro"
    try:
        yield True
    finally:
        connection.close()
        database["NAME"] = name


def _check(check_id, status, message, **details):
    return {"id": check_id, "status": status, "message": message, **details}


def _check_storage(connection, exists, allow_uninitialized):
    tables = _MANAGED_TABLES.intersection(connection.introspection.table_names()) if exists else set()
    if tables == _MANAGED_TABLES:
        return None
    if allow_uninitialized and not tables:
        migrations = MigrationRecorder(connection).applied_migrations() if exists else {}
        if ("control", "0007_managed_configuration") not in migrations:
            return _check("managed.uninitialized", "skip", "尚无托管配置版本，启动前请完成数据库迁移。")
    if not exists:
        return _check("managed.storage", "error", "找不到管理数据库文件，请检查部署配置。")
    return _check("managed.storage", "error", "管理数据库缺少托管配置表，请核对迁移状态。")


@sensitive_variables()
def _revision_checks(managed, baseline, fields, binding, ciphertext, *, status, **revision):
    try:
        overrides, destinations = store._open_overrides(binding, ciphertext)
    except store.ConfigStoreIntegrityError:
        return [_check("managed.integrity", status, "无法核对配置版本的完整性和签名密钥。", **revision)]

    problems = [
        _check(item["code"], status, item["message"], path=item["path"], **revision)
        for item in extensions.module_diagnostics(baseline, overrides=overrides)
        if item["severity"] == "error"
    ]
    for path in sorted(overrides.keys() - fields):
        public_path = path if len(path) <= 255 and _CONFIG_PATH.fullmatch(path) else "managed.overrides"
        problems.append(_check("managed.field_unavailable", status, "目标版本不再接收此配置项。", path=public_path, **revision))
    if problems:
        return problems

    try:
        store._check_credential_destinations(overrides, destinations)
        managed.validate_overrides(baseline, overrides, os.environ)
    except store.ConfigStoreDestinationError:
        return [_check("managed.credential_destination", status, "凭据的使用目标与发布时不一致。", **revision)]
    except ConfigurationError as error:
        public_path = error.field if error.field in fields else "managed.overrides"
        return [_check("managed.config_invalid", status, "配置无法通过目标版本的校验。", path=public_path, **revision)]
    return []


def _check_revisions(version, active):
    managed, baseline = store._schema()
    fields = {item.path for item in managed.managed_fields(baseline) if not item.read_only}
    if active is not None:
        yield from _revision_checks(
            managed, baseline, fields, store._version_binding(active), active.encrypted_overrides,
            status="error", revision="published", version=version,
        )
    for record in ManagedConfigVersion.objects.filter(version__lt=version).iterator():
        yield from _revision_checks(
            managed, baseline, fields, store._version_binding(record), record.encrypted_overrides,
            status="warning", revision="history", version=record.version,
        )
    for draft in ManagedConfigDraft.objects.all().iterator():
        if draft.base_version != version:
            yield _check("managed.draft_stale", "warning", "草稿基于旧版配置，发布前需要撤回并重新编辑。",
                         revision="draft", base_version=draft.base_version)
        yield from _revision_checks(
            managed, baseline, fields, store._draft_binding(draft), draft.encrypted_overrides,
            status="warning", revision="draft", base_version=draft.base_version,
        )


def history_compatibility(actor, versions):
    """Return safe rollback diagnostics for the selected historical revisions."""
    store._require_actor(actor)
    managed, baseline = store._schema()
    fields = {item.path for item in managed.managed_fields(baseline) if not item.read_only}
    return {
        record.version: _revision_checks(
            managed, baseline, fields, store._version_binding(record), record.encrypted_overrides,
            status="warning", revision="history", version=record.version,
        )
        for record in ManagedConfigVersion.objects.filter(version__in=versions).iterator()
    }


def preflight(*, expected_version=None, allow_uninitialized=False):
    checks = []
    version = 0
    try:
        if not managed_config_enabled():
            checks.append(_check("managed.disabled", "skip", "当前部署未启用托管配置。"))
        else:
            connection = connections["default"]
            with _read_only_storage(connection) as exists:
                storage_check = _check_storage(connection, exists, allow_uninitialized)
                if storage_check is not None:
                    checks.append(storage_check)
                else:
                    active = store._latest()
                    version = active.version if active is not None else 0
                    if active is not None and version < 1:
                        checks.append(_check("managed.version", "error", "当前发布版本号无效。"))
                    checks.extend(_check_revisions(version, active))
                    if version != store.get_published_version():
                        checks.append(_check("managed.version_changed", "error", "检查期间发布版本有变更，请重新检查。"))
    except (DatabaseError, OSError):
        checks.append(_check("managed.storage", "error", "无法读取管理数据库，请核对连接与迁移状态。"))
    except ConfigurationError:
        checks.append(_check("managed.schema", "error", "无法生成目标版本的托管配置字段。"))
    if expected_version is not None and expected_version != version:
        checks.append(_check("managed.version_changed", "error", "当前发布版本与预期不一致。"))
    ok = all(item["status"] != "error" for item in checks)
    return {"ok": ok, "published_version": version, "checks": checks}


def _module_paths(overrides, module):
    prefix = f"extensions.{module}."
    return sorted(path for path in overrides if path.startswith(prefix) or (
        path.startswith("realms.") and path.split(".", 2)[-1].startswith(prefix)
    ))


def _dependent_modules(catalog, module):
    dependents = {module}
    while pending := {item["id"] for item in catalog if dependents.intersection(item["requires"])} - dependents:
        dependents.update(pending)
    return sorted(item["id"] for item in catalog if (
        item["configured"] and item["id"] != module and item["id"] in dependents
    ))


@sensitive_variables()
def _affected_record(binding, ciphertext, module):
    try:
        overrides, _ = store._open_overrides(binding, ciphertext)
    except store.ConfigStoreIntegrityError:
        return "unknown"
    return "affected" if _module_paths(overrides, module) else "unaffected"


@sensitive_variables()
def _validate_module_change(managed, baseline, current, candidate):
    managed.validate_overrides(baseline, candidate, os.environ)
    before = store._credential_destinations(current)
    after = store._credential_destinations(candidate)
    if any(before.get(path) != destination for path, destination in after.items()):
        raise store.ConfigStoreDestinationError("变更会改变其他已发布凭据的使用目标。")


@sensitive_variables()
def _retire(module, expected_version, *, apply):
    managed, baseline = store._schema()
    if module not in dict(extensions.module_extensions()):
        raise store.ConfigStoreError("请在仍包含该模块声明的版本中执行退役。")
    active = store._latest()
    version = active.version if active is not None else 0
    store._check_version(expected_version, version)
    current = store._version_overrides(active)
    paths = _module_paths(current, module)
    candidate = {path: value for path, value in current.items() if path not in paths}
    catalog = extensions.module_catalog(baseline)
    deployed = next(item["paths"] for item in catalog if item["id"] == module)
    dependents = _dependent_modules(extensions.module_catalog(baseline, overrides=candidate), module)
    drafts = {"affected": 0, "unknown": 0, "unaffected": 0}
    for draft in ManagedConfigDraft.objects.all().iterator():
        state = _affected_record(store._draft_binding(draft), draft.encrypted_overrides, module)
        drafts[state] += 1
    history = {"affected": [], "unknown": [], "unaffected": []}
    for record in ManagedConfigVersion.objects.all().iterator():
        state = _affected_record(store._version_binding(record), record.encrypted_overrides, module)
        history[state].append(record.version)

    blocking_checks = []
    try:
        _validate_module_change(managed, baseline, current, candidate)
    except ConfigurationError as error:
        if apply:
            raise
        public_fields = {item.path for item in managed.managed_fields(baseline)}
        blocking_checks.append(_check(
            "managed.config_invalid", "error", "清理后的配置未通过校验，请核对依赖和部署配置。",
            path=error.field if error.field in public_fields else "managed.overrides",
        ))
    except store.ConfigStoreDestinationError:
        if apply:
            raise
        blocking_checks.append(_check("managed.credential_destination", "error", "清理会改变其他已发布凭据的使用目标。"))
    if apply:
        if dependents:
            raise store.ConfigStoreError("仍有已配置的模块依赖此模块。请先停用依赖方，再执行退役。")
        if paths:
            version = store._create_version(version, candidate, None, module_change=("managed_config_retire", module))
    else:
        store._check_version(expected_version, store.get_published_version())
    return {
        "module": module,
        "published_version": version,
        "removed_paths" if apply else "affected_paths": paths,
        "deployment_paths": list(deployed),
        "required_by": dependents,
        "blocking_checks": blocking_checks,
        "affected_drafts": drafts["affected"],
        "unverified_drafts": drafts["unknown"],
        "affected_versions": history["affected"],
        "unverified_versions": history["unknown"],
        "ready_to_remove": not (deployed or dependents or blocking_checks or (paths and not apply)),
    }


def retire_module(module, *, expected_version, apply=False):
    """Plan or publish removal of overrides belonging to one declared module."""
    store._require_managed()
    if not isinstance(module, str) or not _MODULE_ID.fullmatch(module):
        raise store.ConfigStoreError("模块 ID 格式无效。")
    if not apply:
        with _read_only_storage(connections["default"]) as exists:
            if not exists:
                raise store.ConfigStoreError("找不到管理数据库文件，请检查部署配置。")
            return _retire(module, expected_version, apply=False)
    with transaction.atomic():
        store._lock_writes()
        return _retire(module, expected_version, apply=True)


def preview_retirement(actor, module, *, expected_version):
    """Return a masked retirement plan to a configuration-center administrator."""
    store._require_actor(actor)
    return retire_module(module, expected_version=expected_version)


def _module_renames(module, mappings):
    renames = []
    for mapping in mappings:
        source, separator, target = mapping.partition("=")
        left, right = _section_reference(source), _section_reference(target)
        if (not separator or not left or not right or left[:2] != right[:2] or left[0] != module
                or not left[2] or not right[2] or not _CONFIG_PATH.fullmatch(source) or not _CONFIG_PATH.fullmatch(target)):
            raise store.ConfigStoreError("请用完整路径映射同一模块、同一目录域下的两个字段。")
        renames.append((source, target))
    if not renames or len({path for pair in renames for path in pair}) != 2 * len(renames):
        raise store.ConfigStoreError("请为每项改名指定互不重复的源路径和目标路径。")
    return renames


@sensitive_variables()
def _rename_check(managed, baseline, deployed, fields, current, source, target):
    old_field = fields.get(source)
    new_field = fields.get(target)
    if old_field is None or new_field is None or old_field.read_only or new_field.read_only:
        return _check("managed.field_unavailable", "error", "请使用同时声明两个可编辑字段的过渡版本。")
    if old_field.secret or new_field.secret:
        return _check("managed.secret_rename", "error", "敏感字段需要按当前使用目标重新配置。")
    if (old_field.kind != new_field.kind or old_field.kind == "json" or source in current and not (
        managed._valid(old_field, current[source]) and managed._valid(new_field, current[source])
    )):
        return _check("managed.field_type", "error", "请核对字段类型和取值要求，并手动迁移该字段。")
    if source in current and (target in current or baseline._lookup(deployed, target.split("."), _ABSENT) is not _ABSENT):
        return _check("managed.target_conflict", "error", "目标字段已有配置，请从受控终端核对并手动处理。")
    return None


@sensitive_variables()
def _migrate(module, renames, expected_version, *, apply):
    managed, baseline = store._schema()
    active = store._latest()
    version = active.version if active is not None else 0
    store._check_version(expected_version, version)
    current = store._version_overrides(active)
    candidate = current.copy()
    fields = {item.path: item for item in managed.managed_fields(baseline)}
    deployed = baseline.to_dict()
    steps = []
    problems = []
    for source, target in renames:
        problem = _rename_check(managed, baseline, deployed, fields, current, source, target)
        if problem:
            problems.append({**problem, "source": source, "target": target})
            continue
        steps.append({
            "source": source, "target": target, "published": source in current,
            "deployed": baseline._lookup(deployed, source.split("."), _ABSENT) is not _ABSENT,
        })
        if source in current:
            candidate[target] = candidate.pop(source)
    if not problems:
        try:
            _validate_module_change(managed, baseline, current, candidate)
        except store.ConfigStoreDestinationError:
            problems.append(_check("managed.credential_destination", "error", "改名会改变已发布凭据的使用目标。"))
        except ConfigurationError as error:
            path = error.field if error.field in fields else "managed.overrides"
            problems.append(_check("managed.config_invalid", "error", "改名后的配置未通过校验，请手动处理。", path=path))
    if apply and not problems and candidate != current:
        version = store._create_version(version, candidate, None, module_change=("managed_config_migrate", module))
    if not apply:
        store._check_version(expected_version, store.get_published_version())
    return {"module": module, "published_version": version, "mappings": steps, "blocking_checks": problems}


def migrate_module_fields(module, mappings, *, expected_version, apply=False):
    """Plan or publish explicit non-secret field renames in a transition release."""
    store._require_managed()
    renames = _module_renames(module, mappings)
    if not apply:
        with _read_only_storage(connections["default"]) as exists:
            if not exists:
                raise store.ConfigStoreError("找不到管理数据库文件，请检查部署配置。")
            return _migrate(module, renames, expected_version, apply=False)
    with transaction.atomic():
        store._lock_writes()
        report = _migrate(module, renames, expected_version, apply=True)
        if report["blocking_checks"]:
            transaction.set_rollback(True)
        return report
