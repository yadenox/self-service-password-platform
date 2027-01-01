"""Discover local plugin metadata without loading provider implementations."""

import json
import math
import re
import sys
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import lru_cache
from hashlib import sha256
from importlib.machinery import ModuleSpec
from importlib.util import module_from_spec, spec_from_file_location
from inspect import isabstract
from itertools import chain
from pathlib import Path
from threading import RLock


KINDS = ('authentication', 'sms', 'locales', 'notifications', 'directory', 'mfa')
_DEFAULT_ROOT = Path(__file__).resolve().parents[1] / 'plugins'
ROOT = _DEFAULT_ROOT
_ID = re.compile(r'[a-z][a-z0-9_-]{0,62}')
_MODULE = re.compile(r'[a-z][a-z0-9_]{0,62}')
_VERSION = re.compile(r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)'
                      r'(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?')
_MAX_MANIFEST = 64 * 1024
_MAX_SCHEMA = 512 * 1024
_COMPATIBILITY_PACKAGES = {
    'authentication': 'utils.oauth.providers',
    'sms': 'utils.sms.providers',
}
_LEGACY_MODULES = {
    **{kind: (package, '_provider') for kind, package in _COMPATIBILITY_PACKAGES.items()},
    'notifications': ('apps.password_manager.office_message_providers', '_provider'),
}
_LOAD_LOCK = RLock()


@dataclass(frozen=True)
class Plugin:
    id: str
    kind: str
    path: Path
    manifest: dict

    @property
    def capabilities(self):
        return tuple(self.manifest['capabilities'])

    @property
    def version(self):
        return self.manifest['version']

    @property
    def label(self):
        return self.manifest.get('label', self.id)


class _Rejection(ValueError):
    """The exception contains only a fixed error code."""


class LegacyProviderUnavailable(ModuleNotFoundError):
    """A compatibility import exists for a plugin that is not installed."""


def _unique_object(pairs):
    contents = {}
    for key, value in pairs:
        if key in contents:
            raise ValueError
        contents[key] = value
    return contents


def _nonfinite(_value):
    raise ValueError


def _finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError
    return result


def _resource(directory, name, *, missing):
    try:
        location = (directory / name).resolve()
        if not location.is_relative_to(directory):
            raise _Rejection('outside_root')
        if location.is_file():
            return location
    except (OSError, RuntimeError):
        raise _Rejection('unreadable') from None
    raise _Rejection(missing)


def _read_object(path, limit, *, invalid):
    try:
        with path.open('rb') as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object,
                          parse_constant=_nonfinite, parse_float=_finite_float)
        if not isinstance(data, dict):
            raise ValueError
        return data
    except OSError:
        raise _Rejection('unreadable') from None
    except (ValueError, RecursionError):
        raise _Rejection(invalid) from None


def _identifier(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _manifest(directory, kind):
    file = _resource(directory, 'manifest.json', missing='missing_manifest')
    data = _read_object(file, _MAX_MANIFEST, invalid='invalid_manifest')
    if type(data.get('apiVersion')) is not int or data['apiVersion'] != 1:
        raise _Rejection('unsupported_api_version')
    if not _identifier(data.get('id')):
        raise _Rejection('invalid_id')
    if data.get('kind') != kind:
        raise _Rejection('kind_mismatch')
    version = data.get('version')
    if not isinstance(version, str) or len(version) > 80 or not _VERSION.fullmatch(version):
        raise _Rejection('invalid_version')
    capabilities = data.get('capabilities')
    if (not isinstance(capabilities, list) or len(capabilities) > 64
            or not all(_identifier(item) for item in capabilities) or len(set(capabilities)) != len(capabilities)):
        raise _Rejection('invalid_capabilities')
    if kind == 'locales' or 'label' in data:
        label = data.get('label')
        if not isinstance(label, str) or len(label) > 80 or not label.strip() or not label.isprintable():
            raise _Rejection('invalid_label')
    return data


def _contains_local_manifest(child, folder):
    try:
        directory = child.resolve()
        if directory == folder or not directory.is_relative_to(folder):
            return False
        manifest = directory / 'manifest.json'
        return manifest.is_symlink() or manifest.exists()
    except (OSError, RuntimeError):
        return False


@lru_cache(maxsize=48)
def _scan_root(root, kind):
    try:
        folder = (root / kind).resolve()
        if folder != root / kind:
            return (), {kind: 'outside_root'}, set(), False, False
        if not folder.exists():
            return (), {}, set(), True, False
        children = sorted(folder.iterdir(), key=lambda child: child.name)
    except (OSError, RuntimeError):
        return (), {kind: 'unreadable'}, set(), False, False

    claims, rejected, shadowed = [], {}, set()
    invalid_directory = False
    for child in children:
        if not _identifier(child.name):
            invalid_directory = invalid_directory or _contains_local_manifest(child, folder)
            continue
        try:
            directory = child.resolve()
            if directory == folder or not directory.is_relative_to(folder):
                raise _Rejection('outside_root')
            if not directory.is_dir():
                continue
            manifest = _manifest(directory, kind)
            shadowed.add(child.name)
            claims.append((child.name, directory, manifest))
        except _Rejection as failure:
            reason = str(failure)
            rejected[child.name] = reason
            if reason != 'missing_manifest':
                shadowed.add(child.name)
        except (OSError, RuntimeError):
            rejected[child.name] = 'unreadable'
            shadowed.add(child.name)

    counts = Counter(manifest['id'] for _, _, manifest in claims)
    plugins = []
    for name, directory, manifest in claims:
        identifier = manifest['id']
        try:
            if counts[identifier] > 1:
                raise _Rejection('duplicate_id')
            if name != identifier:
                raise _Rejection('id_mismatch')
            if kind != 'locales':
                _resource(directory, 'provider.py', missing='missing_provider')
                schema = _resource(directory, 'schema.json', missing='missing_schema')
                _read_object(schema, _MAX_SCHEMA, invalid='invalid_schema')
            plugins.append(Plugin(identifier, kind, directory, manifest))
        except _Rejection as failure:
            rejected[name] = str(failure)
    return tuple(plugins), rejected, shadowed, True, invalid_directory


def _scan(kind):
    if kind not in KINDS:
        return (), {}, set(), False, False
    try:
        root = Path(ROOT).resolve()
    except (OSError, RuntimeError):
        return (), {kind: 'unreadable'}, set(), False, False
    return _scan_root(root, kind)


def _copy_metadata(plugin):
    return replace(plugin, manifest=deepcopy(plugin.manifest))


def discover(kind) -> tuple[Plugin, ...]:
    """Read manifests and check the required resources in one plugin category."""
    return tuple(_copy_metadata(plugin) for plugin in _scan(kind)[0])


def issues(kind, *, include_invalid_directories=False) -> dict[str, str]:
    """Return metadata failures without exposing invalid directory names."""
    _, rejected, _, _, invalid_directory = _scan(kind)
    result = rejected.copy()
    if include_invalid_directories and invalid_directory:
        result['<invalid-directory>'] = 'invalid_directory_name'
    return result


def _execute(specification):
    module = module_from_spec(specification)
    sys.modules[specification.name] = module
    try:
        if specification.loader is not None:
            specification.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(specification.name, None)
        raise
    parent, _, child = specification.name.rpartition('.')
    if parent in sys.modules:
        setattr(sys.modules[parent], child, module)
    return module


def _package(name, location):
    if (module := sys.modules.get(name)) is not None:
        paths = getattr(module, '__path__', ())
        if {Path(path).resolve() for path in paths} != {location}:
            raise _Rejection('module_conflict')
        return
    if (location / '__init__.py').exists():
        initializer = _resource(location, '__init__.py', missing='unreadable')
        specification = spec_from_file_location(name, initializer, submodule_search_locations=[str(location)])
    else:
        specification = ModuleSpec(name, loader=None, is_package=True)
        specification.submodule_search_locations = [str(location)]
    _execute(specification)


def _load_module(plugin, leaf):
    root = Path(ROOT).resolve()
    kind_path = root / plugin.kind
    if (plugin.kind not in KINDS or not _identifier(plugin.id) or kind_path.resolve() != kind_path
            or (kind_path / plugin.id).resolve() != plugin.path
            or plugin.path == kind_path or not plugin.path.is_relative_to(kind_path)):
        raise _Rejection('outside_root')
    namespace = 'plugins' if root == _DEFAULT_ROOT.resolve() else (
        '_sspp_plugins_' + sha256(str(root).encode()).hexdigest()[:24]
    )
    category = f'{namespace}.{plugin.kind}'
    package = f'{category}.{plugin.id}'
    name = f'{package}.{leaf}'
    location = _resource(plugin.path, f'{leaf}.py', missing='missing_provider')
    with _LOAD_LOCK:
        _package(namespace, root)
        _package(category, kind_path)
        _package(package, plugin.path)
        if (module := sys.modules.get(name)) is None:
            module = _execute(spec_from_file_location(name, location))
        elif Path(getattr(module, '__file__', '')).resolve() != location:
            raise _Rejection('module_conflict')
        return module


def load_module(plugin, name):
    """Load an optional Python module beside an installed plugin, or return None."""
    if not isinstance(plugin, Plugin) or plugin.kind == 'locales' or not isinstance(name, str) or not _MODULE.fullmatch(name):
        return None
    if not any(candidate.id == plugin.id and candidate.path == plugin.path for candidate in _scan(plugin.kind)[0]):
        return None
    try:
        return _load_module(plugin, name)
    except (Exception, SystemExit):
        return None


def _publish_legacy_alias(name, module, *, replace_shim=False):
    module.__legacy_provider_alias__ = name
    if replace_shim:
        sys.modules[name] = module
    if sys.modules.setdefault(name, module) is module:
        parent, _, child = name.rpartition('.')
        if parent in sys.modules:
            setattr(sys.modules[parent], child, module)


def load_legacy_provider(name):
    """Redirect a physical compatibility module to its installed provider."""
    package, _, child = name.rpartition('.')
    for kind, (parent, suffix) in _LEGACY_MODULES.items():
        if package != parent or not child.endswith(suffix):
            continue
        identifier = child.removesuffix(suffix)
        for plugin in _scan(kind)[0]:
            if plugin.id == identifier:
                module = _load_module(plugin, 'provider')
                _publish_legacy_alias(name, module, replace_shim=True)
                return module
    raise LegacyProviderUnavailable(f'No installed plugin provides {name}', name=name)


def is_legacy_provider_alias(module, name):
    return vars(module).get('__legacy_provider_alias__') == name


def _implementation(plugin, base):
    with _LOAD_LOCK:
        module = _load_module(plugin, 'provider')
        classes = {
            value for value in vars(module).values()
            if isinstance(value, type) and value is not base and value.__module__ == module.__name__
            and issubclass(value, base) and not isabstract(value)
        }
        if len(classes) != 1:
            raise _Rejection('invalid_provider')
        adapter = next(iter(classes))
        adapter.__plugin__ = _copy_metadata(plugin)
        if module.__name__.startswith('plugins.') and plugin.kind in _LEGACY_MODULES:
            parent, suffix = _LEGACY_MODULES[plugin.kind]
            _publish_legacy_alias(f'{parent}.{plugin.id}{suffix}', module)
        return adapter


def _implementations(plugins, base, on_error):
    for plugin in plugins:
        try:
            adapter = _implementation(plugin, base)
        except (Exception, SystemExit):
            if on_error is not None:
                on_error(plugin.id)
        else:
            yield plugin.id, adapter


def provider_classes(kind, base, on_error=None):
    """Load one concrete provider per plugin and retain compatible legacy providers."""
    if kind == 'locales' or kind not in KINDS:
        return
    plugins, rejected, shadowed, can_use_legacy, _ = _scan(kind)
    if on_error is not None:
        for name in rejected:
            on_error(name)
    implementations = _implementations(plugins, base, on_error)
    if kind not in _COMPATIBILITY_PACKAGES or not can_use_legacy:
        yield from implementations
    else:
        from utils.config.extensions import discover_provider_classes

        legacy = discover_provider_classes(_COMPATIBILITY_PACKAGES[kind], base, exclude=shadowed, on_error=on_error)
        yield from sorted(chain(implementations, legacy), key=lambda item: item[0])
