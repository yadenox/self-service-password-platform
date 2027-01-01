"""Flatten a published management revision into a private deployment candidate."""

import os
import re
import secrets
import stat
from copy import deepcopy
from pathlib import Path

from django.conf import settings
from django.db import DatabaseError, connections
from django.views.decorators.debug import sensitive_variables

from apps.control import config_store
from apps.control.config_lifecycle import _read_only_storage
from apps.control.config_models import ManagedConfigDraft
from apps.control.deployment_changes import DeploymentChangeError, _read_raw
from apps.control.yaml_patch import patch_yaml
from utils.config.config_manager import ConfigManager, _ENV_REFERENCE, _replace_env_vars
from utils.config.django_runtime import build_runtime_settings, config_path
from utils.config.managed import _apply_value, managed_fields, same_config_value, validate_overrides
from utils.config.managed_runtime import get_yaml_baseline, managed_config_enabled
from utils.config.yaml_input import MAX_NATIVE_YAML_BYTES, ConfigYamlError, load_yaml_mapping


CONFIG_NAME = 'config.candidate.yaml'
ENV_NAME = 'candidate.env'
_MISSING = object()
_CONTROL_CHARACTERS = re.compile(r'([\x01-\x1f\x7f-\x9f]+)')


class ConfigExportError(ValueError):
    """A fixed export diagnostic which contains no configuration values."""


def _editor_mapping(source):
    return load_yaml_mapping(source, max_bytes=MAX_NATIVE_YAML_BYTES)


@sensitive_variables()
def _candidate(source, baseline, overrides, environ):
    original = _editor_mapping(source)
    if not same_config_value(_replace_env_vars(original, environ), baseline.to_dict()):
        raise ConfigExportError('部署 YAML 与当前启动配置不一致，请核对文件和进程环境。')

    effective, runtime = validate_overrides(baseline, overrides, environ)
    fields = {field.path: field for field in managed_fields(baseline)}
    reserved = set(environ) | {match[1] for match in _ENV_REFERENCE.finditer(source)}
    values = {}
    counter = 0

    def reference(text):
        nonlocal counter
        while True:
            counter += 1
            name = f'SSPP_MIGRATION_VALUE_{counter}'
            if name not in reserved:
                values[name] = text
                return '${' + name + '}'

    def raw_value(value, *, secret=False):
        if isinstance(value, str) and (secret or _ENV_REFERENCE.search(value)):
            if '\0' in value:
                raise ConfigExportError('待迁移的字符串含 NUL，无法作为环境变量导入。')
            # The installation uses Compose raw env files, which hold one value per line.
            # Let the YAML string retain line separators and other control characters.
            return ''.join(
                part if index % 2 else reference(part)
                for index, part in enumerate(_CONTROL_CHARACTERS.split(value))
            )
        if isinstance(value, list):
            return [raw_value(item) for item in value]
        if isinstance(value, dict):
            return {name: raw_value(item) for name, item in value.items()}
        return value

    proposed = deepcopy(original)
    parsed = baseline.to_dict()
    for path in sorted(overrides, key=lambda key: (key.startswith('realms.'), key)):
        keys = path.split('.')
        value = overrides[path]
        current = ConfigManager._lookup(proposed, keys, _MISSING)
        previous = ConfigManager._lookup(parsed, keys, _MISSING)
        # Retain an existing reference when the published value already matches it.
        if current is not _MISSING and same_config_value(value, previous):
            continue
        _apply_value(proposed, path, raw_value(value, secret=fields[path].secret))

    changes = {}

    def collect(left, right, parent=''):
        for name, value in right.items():
            path = f'{parent}.{name}' if parent else name
            old = left.get(name, _MISSING)
            if same_config_value(old, value):
                continue
            if path not in overrides and isinstance(old, dict) and isinstance(value, dict):
                collect(old, value, path)
            else:
                changes[path] = value

    collect(original, proposed)
    text = patch_yaml(source, changes)
    env_text = ''.join(f'{name}={value}\n' for name, value in values.items())
    # Validate from the serialized artifacts and retain the original environment unchanged.
    exported = dict(line.split('=', 1) for line in env_text.split('\n') if line)
    expanded_env = dict(environ) | exported
    checked = ConfigManager()
    checked._config = _replace_env_vars(_editor_mapping(text), expanded_env)
    if not same_config_value(checked.to_dict(), effective.to_dict()):
        raise ConfigExportError('候选配置与当前发布配置的生效值不同。')
    checked.validate()
    if not same_config_value(build_runtime_settings(checked, expanded_env), runtime):
        raise ConfigExportError('候选配置与当前发布版本的运行设置不同。')
    build_runtime_settings(checked, expanded_env | {'SSPP_FILE_CONFIG': '1', 'SSPP_MANAGED_CONFIG': '0'})
    return text, env_text, len(values)


@sensitive_variables()
def _write_candidates(directory, files, recheck):
    if os.name != 'posix':
        raise ConfigExportError('请在支持 POSIX 文件权限的部署环境生成候选文件。')
    try:
        dirfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise ConfigExportError('请指定预先创建的私有输出目录。') from None

    stages, linked = {}, []
    try:
        status = os.fstat(dirfd)
        if status.st_uid != os.geteuid() or stat.S_IMODE(status.st_mode) != 0o700:
            raise ConfigExportError('输出目录须由当前用户持有，权限须为 0700。')
        for name in (CONFIG_NAME, ENV_NAME):
            try:
                os.stat(name, dir_fd=dirfd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise ConfigExportError('输出目录已有候选文件，请使用新目录。')
        for name, content in files.items():
            stage = f'.sspp-export-{secrets.token_hex(16)}'
            descriptor = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dirfd)
            stages[name] = stage
            with os.fdopen(descriptor, 'wb') as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(content.encode('utf-8'))
                stream.flush()
                os.fsync(stream.fileno())
        recheck()
        # Publish the environment first so a visible YAML file never refers to a missing sidecar.
        for name, stage in stages.items():
            os.link(stage, name, src_dir_fd=dirfd, dst_dir_fd=dirfd, follow_symlinks=False)
            linked.append(name)
        os.fsync(dirfd)
    except OSError:
        for name in reversed(linked):
            os.unlink(name, dir_fd=dirfd)
        raise ConfigExportError('无法安全创建候选文件，请核对目录权限并重试。') from None
    finally:
        try:
            for stage in stages.values():
                os.unlink(stage, dir_fd=dirfd)
        finally:
            os.close(dirfd)


@sensitive_variables()
def export_published_config(*, expected_version=None, output_dir=None, allow_drafts=False):
    if not managed_config_enabled():
        raise ConfigExportError('请在启用了数据库托管配置的旧部署环境中运行。')
    if output_dir is not None and expected_version is None:
        raise ConfigExportError('生成候选文件时请同时指定 --expected-version。')
    if expected_version is not None and expected_version < 0:
        raise ConfigExportError('版本号必须为非负整数。')

    connection = connections['default']
    source_path = Path(getattr(settings, 'CONFIG_FILE', None) or config_path(os.environ))
    source_error = '无法读取当前部署的原始 YAML。'
    try:
        source = _read_raw(source_path, source_error)
        with _read_only_storage(connection) as exists:
            if not exists:
                raise ConfigExportError('找不到管理数据库，请核对部署配置。')
            published = config_store.get_published_configuration()
            version = published.version if published is not None else 0
            if published is not None and (type(version) is not int or version < 1):
                raise ConfigExportError('当前发布版本号无效。')
            if expected_version is not None and version != expected_version:
                raise ConfigExportError('当前发布版本与预期不一致，请先运行演练。')
            drafts = ManagedConfigDraft.objects.count()
            if output_dir is not None and drafts and not allow_drafts:
                raise ConfigExportError(f'存在 {drafts} 份未发布草稿，请处理草稿或使用 --allow-drafts 继续。')

            def recheck():
                if version != config_store.get_published_version() or drafts != ManagedConfigDraft.objects.count():
                    raise ConfigExportError('导出期间发布版本或草稿数量发生变化，请重新演练。')
                if source != _read_raw(source_path, source_error):
                    raise ConfigExportError('导出期间部署 YAML 已变化，请重新演练。')

            text, env_text, variables = _candidate(
                source.decode('utf-8'), get_yaml_baseline(),
                published.overrides if published is not None else {}, dict(os.environ),
            )
            if output_dir is None:
                recheck()
            else:
                files = {ENV_NAME: env_text} if env_text else {}
                files[CONFIG_NAME] = text
                _write_candidates(output_dir, files, recheck)
    except ConfigExportError:
        raise
    except (DatabaseError, config_store.ConfigStoreError):
        raise ConfigExportError('无法读取当前发布配置，请核对管理库、签名密钥及发布版本。') from None
    except DeploymentChangeError:
        raise ConfigExportError(source_error) from None
    except ConfigYamlError:
        raise ConfigExportError('无法无损处理部署 YAML，请核对单文档、锚点和重复键。') from None
    except Exception:
        raise ConfigExportError('无法通过候选配置校验，请核对原 YAML 和当前发布版本。') from None
    return version, drafts, variables
