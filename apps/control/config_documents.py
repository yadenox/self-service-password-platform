"""Public YAML presentation. Only config_yaml validates values and authorizes changes."""

import inspect
import re
import sys
from copy import deepcopy
from functools import lru_cache
from io import StringIO
from pathlib import Path

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.error import YAMLError

from utils import plugins
from utils.config.managed import same_config_value

from .config_reference import display_example_notes, display_field_hint, field_hint, layout_example
from .config_text import field_label
from .config_yaml import ConfigYamlError, MAX_YAML_BYTES, dump_managed_yaml, load_yaml_mapping
from .presentation import group_label


_PRIVATE = re.compile(
    r'(?i)(?:pass(?:word|wd|phrase)|secret|token|private[_ -]?key|access[_ -]?key|api[_ -]?key|'
    r'credential|密码|口令|令牌|密钥|凭据|authorization|bearer\s|://[^/\s]*@|\$\{|'
    r'(?<!\w)(?=[A-Za-z0-9_+/=-]*[a-zA-Z0-9])[A-Za-z0-9_+/=-]{32,}(?!\w))'
)
_INVALID = (ConfigYamlError, YAMLError, ValueError, TypeError, OverflowError, RecursionError, AttributeError,
            IndexError, KeyError, AssertionError)


def _private_values(data):
    if isinstance(data, dict):
        for key, value in data.items():
            if _PRIVATE.search(str(key)) and isinstance(value, str) and value:
                yield value
            yield from _private_values(value)
    elif isinstance(data, list):
        for value in data:
            yield from _private_values(value)


def check_comments(text, baseline, secrets=()):
    if '#' not in text:
        return
    # Ignore hash signs inside quoted scalars and literal blocks.
    try:
        start = 0
        notes = []
        for token in yaml.scan(text):
            if isinstance(token, yaml.tokens.ScalarToken):
                notes.append(text[start:token.start_mark.index])
                start = token.end_mark.index
        notes.append(text[start:])
    except yaml.YAMLError:
        raise ConfigYamlError('无法读取 YAML 注释。') from None
    comments = '\n'.join(line.partition('#')[2] for note in notes for line in note.splitlines() if '#' in line)
    if comments and (_PRIVATE.search(comments) or any(
        value and value in comments for value in (*secrets, *_private_values(baseline.to_dict()))
        if isinstance(value, str)
    )):
        raise ConfigYamlError('注释中可能包含敏感信息，请移除相关内容。')


def _reader():
    reader = YAML(typ='rt', pure=True)
    reader.preserve_quotes = True
    reader.width = MAX_YAML_BYTES
    return reader


def _emit(tree):
    output = StringIO()
    _reader().dump(tree, output)
    return output.getvalue()


def _parse(source):
    # Enforce the existing tag, alias, depth, node and size limits before round-tripping.
    load_yaml_mapping(source, max_bytes=512 * 1024)
    tree = _reader().load(source)
    if not isinstance(tree, CommentedMap):
        return CommentedMap()
    return tree


def _project(tree, expected, paths, prefix=''):
    """Keep layout only for authorized keys. Effective values always win."""
    for key in list(tree):
        if key not in expected:
            del tree[key]
            tree.ca.items.pop(key, None)
    for key, value in expected.items():
        path = prefix + key
        if isinstance(value, dict) and path not in paths and isinstance(tree.get(key), CommentedMap):
            _project(tree[key], value, paths, path + '.')
        elif key not in tree or tree[key] != value or isinstance(value, bool) != isinstance(tree[key], bool):
            tree[key] = value
    return tree


def _overlay(tree, part):
    for key, value in part.items():
        if isinstance(value, CommentedMap) and isinstance(tree.get(key), CommentedMap):
            _overlay(tree[key], value)
        else:
            tree[key] = value
        if key in part.ca.items:
            tree.ca.items[key] = part.ca.items[key]
    if part.ca.comment and not tree.ca.comment:
        tree.ca.comment = part.ca.comment


@lru_cache(maxsize=8)
def _template(source):
    return _parse(source)


def _projected(source, expected, paths, *, template=False):
    tree = deepcopy(_template(source)) if template else _parse(source)
    return _project(tree, expected, paths)


def editor_text(rows, baseline, documents, key):
    """Keep validated user text byte-for-byte when no projection is needed."""
    plain = dump_managed_yaml(rows)
    expected = load_yaml_mapping(plain)
    paths = {item['path'] for item in rows if not item['secret'] and not item['read_only']}
    source = documents.get(key) or documents.get('*') or getattr(baseline, '_yaml_source', '')
    if not source and not documents:
        return plain
    try:
        if documents.get(key) and (key != '*' or len(documents) == 1):
            text = documents[key]
            if same_config_value(load_yaml_mapping(text), expected):
                check_comments(text, baseline)
                return text
        if not expected:
            return plain
        tree = (_projected(source, expected, paths, template=key not in documents and '*' not in documents)
                if source else CommentedMap(expected))
        if key == '*':
            for group, text in documents.items():
                if group == '*':
                    continue
                subset = dump_managed_yaml([r for r in rows if r['module_id'] == group])
                values = load_yaml_mapping(subset)
                if values:
                    _overlay(tree, _projected(text, values, paths))
        rendered = _emit(tree)
        check_comments(rendered, baseline)
        if same_config_value(load_yaml_mapping(rendered), expected):
            return rendered
    except _INVALID:
        # Never expose parser errors, unrecognized fields or the underlying file.
        pass
    return plain


def edited_documents(text, rows, baseline, documents, key):
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    current = editor_text(rows, baseline, documents, key)
    if text == current or text.strip() == '{}' or (not text.strip() and load_yaml_mapping(current)):
        return documents
    updated = {} if key == '*' else documents.copy()
    updated[key] = text
    return updated


@lru_cache(maxsize=64)
def _example(path):
    with path.open(encoding='utf-8') as stream:
        return stream.read(512 * 1024 + 1)


def _safe_example_notes(rendered):
    lines = []
    for line in rendered.splitlines():
        value, _, comment = line.partition('#')
        if _PRIVATE.search(comment):
            if not value.strip():
                continue
            line = value.rstrip()
        lines.append(line)
    return '\n'.join(lines) + '\n'


def _adapter_example(adapter, kind, name):
    plugin = vars(adapter).get('__plugin__')
    if plugin is None:
        return Path(inspect.getfile(adapter)).with_suffix('.yaml.example')
    if not isinstance(plugin, plugins.Plugin) or plugin.kind != kind or plugin.id != name:
        return None
    folder = Path(plugins.ROOT).resolve() / kind
    directory = (folder / name).resolve(strict=True)
    if (folder.resolve() != folder or directory != plugin.path
            or directory == folder or not directory.is_relative_to(folder)):
        return None
    example = (directory / 'config.yaml.example').resolve(strict=True)
    return example if example.is_relative_to(directory) and example.is_file() else None


def module_example(rows, *, native=False):
    from utils.config.extensions import _providers

    plain = (dump_managed_yaml(rows, example=True, note=field_hint) if native else
             dump_managed_yaml(rows, example=True))
    if not rows:
        return plain
    realm = rows[0].get('realm')
    prefix = f'realms.{realm}.' if rows[0]['path'].startswith('realms.') else ''
    topic = rows[0]['path'].removeprefix(prefix).split('.')
    paths = []
    adapter = None
    kind = name = None
    if len(topic) >= 2 and topic[0] in ('oauth_providers', 'sms'):
        name = topic[1]
        kind = 'authentication' if topic[0] == 'oauth_providers' else 'sms'
        adapter = _providers('oauth' if kind == 'authentication' else 'sms').get(name)
    elif len(topic) >= 2 and topic[0] == 'extensions':
        adapter = sys.modules.get(f'utils.config.modules.{topic[1]}')
    elif len(topic) >= 3 and topic[:2] == ['notifications', 'office']:
        from apps.password_manager.office_notifications import office_message_adapters

        kind, name = 'notifications', topic[2]
        adapter = office_message_adapters().get(name)
    if adapter:
        try:
            if file := _adapter_example(adapter, kind, name):
                paths.append(file)
        except (TypeError, OSError, RuntimeError):
            pass
    for file in paths:
        try:
            text = _example(file)
            example = load_yaml_mapping(text, max_bytes=512 * 1024)
            permitted = {r['path'].removeprefix(prefix) for r in rows if not r['secret'] and not r['read_only']}
            subset = {}
            for path in sorted(permitted):
                parts = path.split('.')
                value = example
                for part in parts:
                    if not isinstance(value, dict) or part not in value:
                        break
                    value = value[part]
                else:
                    target = subset
                    for part in parts[:-1]:
                        target = target.setdefault(part, {})
                    target[parts[-1]] = value
            if not subset:
                continue
            tree = _projected(text, subset, permitted, template=True)
            if prefix:
                tree = {'realms': {realm: tree}}
                subset = {'realms': {realm: subset}}
            rendered = _emit(tree)
            rendered = _safe_example_notes(rendered)
            if same_config_value(load_yaml_mapping(rendered), subset):
                return rendered
        except (OSError, UnicodeError, *_INVALID):
            continue
    return plain if native else _safe_example_notes(plain)


def _section_sample(fields, native):
    example = module_example([r for r in fields if not r['secret']], native=native)
    credentials = [r for r in fields if r['secret'] and not r['read_only']]
    if not native or not credentials:
        return example
    tree = _parse(example)
    for field in credentials:
        target = tree
        *keys, leaf = field['path'].split('.')
        for key in keys:
            target = target.setdefault(key, CommentedMap())
        target[leaf] = ''
        target.yaml_add_eol_comment(' '.join(field_hint(field).splitlines()), key=leaf)
    return _emit(tree)


def document_tools(rows, *, native=False):
    """Only publish field names, display labels and example values."""
    modules = {}
    labels = {}
    for item in rows:
        if item['read_only'] or (item['secret'] and not native):
            continue
        labels[item['path']] = field_label(item)
        modules.setdefault(item['module_id'], []).append(item)
    tools = {
        'labels': labels,
        'sections': [{'id': name, 'label': group_label(fields[0]), 'text': _section_sample(fields, native)}
                     for name, fields in modules.items()],
    }
    if native:
        for section in tools['sections']:
            section['text'] = layout_example(section['text'])
        hints = display_example_notes()
        hints.update((r['path'], display_field_hint(r)) for r in rows)
        tools['hints'] = hints
    return tools


def _contains(data, path):
    for key in path.split('.'):
        if not isinstance(data, dict) or key not in data:
            return False
        data = data[key]
    return True


def removed_overrides(source, rows, overrides):
    """Only visible, explicit, public values participate in full-document deletion."""
    previous = load_yaml_mapping(dump_managed_yaml(rows))
    proposed = load_yaml_mapping(source)
    if previous and not proposed:
        raise ConfigYamlError('不能清空整份配置。请逐项修改并预览差异。')
    removed = []
    for item in rows:
        path = item['path']
        if item['secret'] or item['read_only'] or not _contains(previous, path) or _contains(proposed, path):
            continue
        if path not in overrides:
            raise ConfigYamlError(f'{path} 来自启动 YAML，删除该行不能清除启动值。请保留此项或直接修改它的值。')
        removed.append(path)
    return removed


def section_insertions(source, rows, *, native=False):
    """Plan insertions without sending submitted text back or reformatting existing lines."""
    data = load_yaml_mapping(source, max_bytes=512 * 1024)
    example = _section_sample([r for r in rows if not r['read_only']], native)
    paths = {r['path'] for r in rows}
    patches = []
    locations = []
    lines = source.split('\n')
    expected = deepcopy(data)

    def visit(node, sample, target, prefix='', line=0):
        children = {key.value: (key, value) for key, value in node.value} if node else {}
        missing = CommentedMap()
        for key, value in sample.items():
            path = prefix + key
            if key not in target:
                missing[key] = value
                if key in sample.ca.items:
                    missing.ca.items[key] = sample.ca.items[key]
                target[key] = value
                continue
            name, child = children[key]
            if path in paths:
                locations.append(name.start_mark.line)
            elif isinstance(child, yaml.MappingNode) and isinstance(value, CommentedMap):
                visit(child, value, target[key], path + '.', name.start_mark.line + 1)
            else:
                raise ConfigYamlError('已有配置段的结构与示例不一致，请对照示例手动编辑。')
        if not missing:
            return
        if node and node.flow_style:
            raise ConfigYamlError('行内映射不能自动补入字段。请展开为多行或对照示例手动编辑。')
        indent = ' ' * node.start_mark.column if node else ''
        rendered = _emit(missing)
        if native:
            rendered = layout_example(rendered, prefix)
        block = '\n'.join(indent + part for part in rendered.rstrip('\n').split('\n'))
        patches.append({'line': line, 'text': block})

    try:
        tree = yaml.compose(source, Loader=yaml.SafeLoader)
        # Insert before leading comments so the original heading stays with its section.
        first = tree.start_mark.line if tree else len(lines)
        start = next((i + 1 for i, line in enumerate(lines[:first]) if line.strip() == '---'), 0)
        visit(tree, _parse(example), expected, line=start)
        patches.sort(key=lambda patch: patch['line'], reverse=True)
        for patch in patches:
            lines.insert(patch['line'], patch['text'])
        if not same_config_value(load_yaml_mapping('\n'.join(lines), max_bytes=512 * 1024), expected):
            raise ConfigYamlError('无法安全补入配置，请对照示例手动编辑。')
    except ConfigYamlError:
        raise
    except (yaml.YAMLError, *_INVALID):
        raise ConfigYamlError('无法补入配置，请检查 YAML 结构。') from None
    return {'patches': patches, 'line': patches[-1]['line'] if patches else min(locations, default=0)}
