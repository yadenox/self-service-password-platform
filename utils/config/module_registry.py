"""Discover trusted module declarations before Django initializes its apps."""

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from logging import getLogger
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from utils.config.extensions import ConfigExtension


logger = getLogger('utils.config.extensions')
_IDENTIFIER = re.compile(r'[a-z][a-z0-9_-]*\Z')
_REALM_NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,62}\Z')
_VERSION = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}\Z')
_LOAD_MESSAGES = {
    'missing': '找不到配置所引用的模块。请核对当前安装版本。',
    'invalid': '模块配置声明无效。请核对当前安装版本。',
    'import-error': '模块导入失败。请核对当前安装版本和依赖。',
}


@dataclass(frozen=True)
class ModuleMetadata:
    """Optional release metadata for a module with a CONFIG_EXTENSION declaration."""

    version: str | None = None
    requires: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Module:
    status: str
    extension: 'ConfigExtension | None' = None
    metadata: ModuleMetadata = ModuleMetadata()


def _is_identifier(value):
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _valid_metadata(name, metadata):
    if not isinstance(metadata, ModuleMetadata):
        return False
    version = metadata.version
    if version is not None and (not isinstance(version, str) or not _VERSION.fullmatch(version)):
        return False
    for names in (metadata.requires, metadata.conflicts):
        if (not isinstance(names, tuple) or not all(_is_identifier(item) for item in names)
                or len(set(names)) != len(names) or name in names):
            return False
    return not set(metadata.requires).intersection(metadata.conflicts)


@lru_cache(maxsize=1)
def _discovered_modules():
    from utils.config.extensions import _import_extensions, _valid_extension

    result = {}

    def import_failed(name):
        result[name] = _Module('import-error')

    for name, module in _import_extensions('utils.config.modules', on_error=import_failed):
        extension = vars(module).get('CONFIG_EXTENSION')
        metadata = vars(module).get('MODULE_METADATA', ModuleMetadata())
        if _valid_extension(extension, kind='module') and _valid_metadata(name, metadata):
            result[name] = _Module('available', extension, metadata)
        else:
            result[name] = _Module('invalid')
            logger.warning('Invalid configuration extension in %s', module.__name__)
    return result


def module_extensions():
    """Keep the existing (name, ConfigExtension) discovery interface."""
    modules = _discovered_modules()
    return tuple((name, module.extension) for name, module in modules.items()
                 if module.extension and _dependency_problem(name, modules) is None)


module_extensions.cache_clear = _discovered_modules.cache_clear


def _diagnostic(code, path, severity, message):
    return {'code': code, 'path': path, 'severity': severity, 'message': message}


def _section_reference(path):
    parts = path.split('.')
    if len(parts) >= 2 and parts[0] == 'extensions' and _is_identifier(parts[1]):
        return parts[1], '.'.join(parts[:2]), '.'.join(parts[2:])
    if (len(parts) >= 4 and parts[0] == 'realms' and parts[2] == 'extensions'
            and _REALM_NAME.fullmatch(parts[1]) and _is_identifier(parts[3])):
        return parts[3], '.'.join(parts[:4]), '.'.join(parts[4:])
    return None


def _configured_sections(config, overrides):
    sections = defaultdict(dict)
    overridden_fields = defaultdict(set)
    diagnostics = []

    def add(values, root):
        if not isinstance(values, dict):
            diagnostics.append(_diagnostic('module-invalid-section', root, 'error', '扩展配置须填写为映射。'))
            return
        for name, contents in values.items():
            if _is_identifier(name):
                sections[name][f'{root}.{name}'] = contents
            else:
                diagnostics.append(_diagnostic('module-invalid-id', root, 'error', '模块标识仅接受小写字母、数字、下划线及连字符。'))

    if config is not None:
        data = config.to_dict()
        add(data.get('extensions', {}), 'extensions')
        realms = data.get('realms', {})
        if isinstance(realms, dict):
            for realm, values in realms.items():
                if isinstance(realm, str) and _REALM_NAME.fullmatch(realm) and isinstance(values, dict):
                    add(values.get('extensions', {}), f'realms.{realm}.extensions')

    for path in overrides or ():
        reference = _section_reference(path) if isinstance(path, str) else None
        if reference:
            name, section, field = reference
            sections[name].setdefault(section, {})
            if field:
                overridden_fields[section].add(field)
    return sections, overridden_fields, diagnostics


def _dependency_problem(name, modules, chain=()):
    if name in chain:
        return 'module-dependency-cycle', f'模块依赖存在循环，请核对 {name} 的声明。'
    for required in modules[name].metadata.requires:
        if required not in modules or modules[required].status != 'available':
            return 'module-dependency-unavailable', f'依赖的模块 {required} 无法加载。'
        problem = _dependency_problem(required, modules, (*chain, name))
        if problem is not None:
            return problem
    return None


def _section_realm(path):
    return path.split('.')[1] if path.startswith('realms.') else None


def _scope_overlaps(left, right):
    left_realm = _section_realm(left)
    right_realm = _section_realm(right)
    return left_realm is None or right_realm is None or left_realm == right_realm


def _unknown_fields(values, declared, section, prefix=''):
    for key, value in values.items():
        if not _is_identifier(key):
            yield section
            continue
        path = f'{prefix}{key}'
        if path in declared:
            continue
        if isinstance(value, dict) and any(field.startswith(f'{path}.') for field in declared):
            yield from _unknown_fields(value, declared, section, f'{path}.')
        else:
            yield f'{section}.{path}'


def _module_field_diagnostics(module, sections, overridden_fields, *, has_realms):
    extension = module.extension
    for section, values in sections.items():
        if not isinstance(values, dict):
            yield _diagnostic('module-invalid-section', section, 'error', '扩展配置须填写为映射。')
            continue
        if not (extension.fields or extension.realm_fields):
            continue
        if not has_realms:
            fields = (*extension.fields, *extension.realm_fields)
        else:
            fields = extension.realm_fields if _section_realm(section) else extension.fields
        declared = {item.path for item in fields}
        unknown = set(_unknown_fields(values, declared, section))
        for field in overridden_fields.get(section, set()) - declared:
            path = f'{section}.{field}' if all(_is_identifier(key) for key in field.split('.')) else section
            unknown.add(path)
        for path in sorted(unknown):
            yield _diagnostic('module-unknown-field', path, 'warning', '当前模块声明中没有这个配置项。')


def _module_catalog(config, overrides):
    from utils.config.extensions import module_extensions as declared_extensions

    modules = _discovered_modules().copy()
    for name, extension in declared_extensions():
        if name not in modules or modules[name].extension is not extension:
            modules[name] = _Module('available', extension)
    sections, overridden_fields, diagnostics = _configured_sections(config, overrides)
    has_realms = config is not None and config.has_realms
    catalog = []
    referenced = set(sections)
    for name in sorted(modules.keys() | referenced):
        module = modules.get(name, _Module('missing'))
        configured = name in referenced
        paths = tuple(sorted(sections.get(name, ())))
        display_paths = paths or (f'extensions.{name}',)
        status = module.status
        severity = 'error' if configured else 'warning'
        if module.extension is None:
            issues = [_diagnostic(f'module-{status}', path, severity, _LOAD_MESSAGES[status]) for path in display_paths]
        else:
            issues = list(_module_field_diagnostics(module, sections.get(name, {}), overridden_fields,
                                                   has_realms=has_realms))
            problem = _dependency_problem(name, modules)
            if problem is not None:
                code, message = problem
                issues.extend(_diagnostic(code, path, severity, message) for path in display_paths)
                status = 'blocked'
            conflicts = set(module.metadata.conflicts) | {
                other for other in referenced if other in modules and name in modules[other].metadata.conflicts
            }
            for conflict in sorted(conflicts & referenced):
                for path in paths:
                    if any(_scope_overlaps(path, other) for other in sections[conflict]):
                        message = f'模块 {name} 与 {conflict} 不能在同一目录域同时配置。'
                        issues.append(_diagnostic('module-conflict', path, 'error', message))
            if configured:
                status = 'blocked' if any(item['severity'] == 'error' for item in issues) else 'configured'

        catalog.append({
            'id': name,
            'label': module.extension.label if module.extension else name,
            'version': module.metadata.version,
            'requires': module.metadata.requires,
            'conflicts': module.metadata.conflicts,
            'status': status,
            'configured': configured,
            'paths': paths,
            'diagnostics': tuple(issues),
        })
        diagnostics.extend(issues)
    return tuple(catalog), tuple(diagnostics)


def module_catalog(config=None, *, overrides=None):
    """Return module and configuration status without exposing configuration values."""
    return _module_catalog(config, overrides)[0]


def module_diagnostics(config, *, overrides=None):
    """Return safe deployment and managed configuration diagnostics."""
    return _module_catalog(config, overrides)[1]
