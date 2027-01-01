"""Apply form changes at YAML node positions without serializing the document."""

import re
from bisect import bisect_left, bisect_right
from copy import deepcopy
from dataclasses import dataclass
from itertools import chain

import yaml
from django.views.decorators.debug import sensitive_variables
from yaml.nodes import MappingNode, ScalarNode, SequenceNode
from yaml.tokens import FlowEntryToken, ScalarToken

from utils.config.managed import same_config_value

from .config_yaml import ConfigYamlError, _ConfigDumper, load_yaml_mapping


_LIMIT = 512 * 1024
_PATH_PART = re.compile(r'[A-Za-z0-9_-]+')
_BREAK = re.compile(r'\r\n|[\n\r\x85\u2028\u2029]')
_COMMENT = re.compile(r'#[^\r\n\x85\u2028\u2029]*')
_SEQUENCE_PREFIX = re.compile(r' *(?:- +)+')
_MISSING = object()


def _unsafe():
    return ConfigYamlError('无法安全回写 YAML，请检查配置的路径和结构。')


def _operations(changes, remove):
    if not isinstance(changes, dict) or isinstance(remove, str):
        raise _unsafe()
    operations = {}
    for path, value in chain(changes.items(), ((path, _MISSING) for path in remove)):
        if not isinstance(path, str):
            raise _unsafe()
        parts = tuple(path.split('.'))
        if len(parts) >= 20 or not all(_PATH_PART.fullmatch(part) for part in parts) or parts in operations:
            raise _unsafe()
        operations[parts] = value
    for parts in operations:
        if any(parts[:index] in operations for index in range(1, len(parts))):
            raise _unsafe()
    return operations


def _target(current, operations):
    updated = deepcopy(current)
    for parts, value in operations.items():
        section = updated
        for index, part in enumerate(parts):
            if any('.'.join(parts[index:end]) in section for end in range(index + 2, len(parts) + 1)):
                raise _unsafe()
            if index == len(parts) - 1:
                if value is _MISSING:
                    section.pop(part, None)
                else:
                    section[part] = value
                break
            child = section.get(part, _MISSING)
            if child is _MISSING or child is None:
                if value is _MISSING:
                    break
                child = section[part] = {}
            if not isinstance(child, dict):
                raise _unsafe()
            section = child
    return updated


def _render(value, *, flow, style=None):
    return yaml.dump(value, Dumper=_ConfigDumper, allow_unicode=True, sort_keys=False,
                     width=_LIMIT, default_flow_style=flow, default_style=style).removesuffix('\n...\n').rstrip('\n')


def _end(node):
    # A block collection's end mark may include the next key's leading comments.
    if isinstance(node, MappingNode) and not node.flow_style:
        key, child = node.value[-1]
        return max(key.end_mark.index, _end(child))
    if isinstance(node, SequenceNode) and not node.flow_style:
        return _end(node.value[-1])
    return node.end_mark.index


@dataclass(frozen=True)
class _Edit:
    start: int
    end: int
    text: str


class _Source:
    @sensitive_variables()
    def __init__(self, text):
        self.text = text
        breaks = list(_BREAK.finditer(text))
        self.line_starts = [0, *(line.end() for line in breaks)]
        self.newline = breaks[0].group() if breaks else '\n'
        self.terminated = self.line_starts[-1] == len(text)
        self.comments = []
        self.commas = []
        self.edits = []
        cursor = 0
        for token in yaml.scan(text, Loader=yaml.SafeLoader):
            start, end = token.start_mark.index, token.end_mark.index
            if start < cursor or start == end:
                continue
            self.comments.extend(match.start() for match in _COMMENT.finditer(text, cursor, start))
            if isinstance(token, ScalarToken) and token.style in ('|', '>'):
                first_break = _BREAK.search(text, start, end)
                header = _COMMENT.search(text, start, first_break.start() if first_break else end)
                if header:
                    self.comments.append(header.start())
            if isinstance(token, FlowEntryToken):
                self.commas.append(start)
            cursor = end
        self.comments.extend(match.start() for match in _COMMENT.finditer(text, cursor))

    def start_line(self, offset):
        return self.line_starts[bisect_right(self.line_starts, offset) - 1]

    def past_line(self, offset):
        index = bisect_left(self.line_starts, offset)
        return self.line_starts[index] if index < len(self.line_starts) else len(self.text)

    def comment_between(self, start, end):
        index = bisect_left(self.comments, start)
        return self.comments[index] if index < len(self.comments) and self.comments[index] < end else None

    def comma_between(self, start, end):
        index = bisect_left(self.commas, start)
        return self.commas[index] if index < len(self.commas) and self.commas[index] < end else None

    def edit(self, start, end, text):
        self.edits.append(_Edit(start, end, text))

    def finish(self):
        result = []
        cursor = 0
        for edit in sorted(self.edits, key=lambda part: (part.start, part.end)):
            if edit.start < cursor:
                raise _unsafe()
            result.extend((self.text[cursor:edit.start], edit.text))
            cursor = edit.end
        result.append(self.text[cursor:])
        return ''.join(result)

    def indent(self, rendered, spaces):
        return rendered.replace('\n', self.newline + ' ' * spaces)

    def notes(self, start, end):
        """Keep standalone notes and blank lines from a removed block."""
        preserved = []
        cursor = start
        for line in self.text[start:end].splitlines(keepends=True):
            stop = cursor + len(line)
            comment = self.comment_between(cursor, stop)
            if comment is not None:
                leading = len(line) - len(line.lstrip(' \t'))
                preserved.append(line[:leading] + self.text[comment:stop])
            elif not line.strip():
                preserved.append(line)
            cursor = stop
        return ''.join(preserved)

    def append_block(self, offset, values, spaces):
        fragment = ' ' * spaces + self.indent(_render(values, flow=False), spaces)
        prefix = self.newline if offset and self.start_line(offset) != offset else ''
        suffix = self.newline if offset != len(self.text) or self.terminated else ''
        self.edit(offset, offset, prefix + fragment + suffix)

    def append_flow(self, close, values, *, kept, trailing_comma):
        leading = (' ' if trailing_comma else ', ') if kept else ''
        self.edit(close, close, leading + _render(values, flow=True)[1:-1])

    def remove_flow_member(self, start, end, comma):
        self.edit(start, end, self.notes(start, end))
        if comma is not None:
            self.edit(comma, comma + 1, '')

    def replace_value(self, node, value, *, flow, mapping_member):
        start, end = node.start_mark.index, _end(node)
        indent = node.start_mark.column
        on_own_line = self.text[self.start_line(start):start] == ' ' * indent
        block = isinstance(node, (MappingNode, SequenceNode)) and not node.flow_style
        use_flow = flow or not (block and on_own_line)
        style = node.style if isinstance(node, ScalarNode) and node.style in ("'", '"') and type(value) is str else None
        fragment = self.indent(_render(value, flow=use_flow, style=style), indent)
        if start == end:
            before = self.text[start - 1:start]
            fragment = (': ' if flow and mapping_member and before != ':' else ' ') + fragment
        elif isinstance(node, ScalarNode) and node.style in ('|', '>'):
            # The block scalar includes the indicator line's note and its line ending.
            first_break = _BREAK.search(self.text, start, end)
            if first_break:
                comment = self.comment_between(start, first_break.start())
                if comment is not None:
                    gap = len(self.text[start:comment]) - len(self.text[start:comment].rstrip(' \t'))
                    fragment += self.text[comment - gap:first_break.start()]
                notes = self.notes(first_break.end(), end)
                if self.start_line(end) == end or notes:
                    fragment += first_break.group()
                fragment += notes
        elif block and on_own_line:
            end_of_line = self.past_line(end)
            notes = self.notes(self.start_line(start), end_of_line)
            if notes:
                end = end_of_line
                fragment += self.newline + notes
            elif self.start_line(end) == end:
                fragment += self.newline
        elif self.comment_between(start, end) is not None:
            raise _unsafe()
        elif self.start_line(end) == end and end > start:
            fragment += self.newline
        self.edit(start, end, fragment)


def _block_mapping(source, node, old, new):
    for key, child in node.value:
        name = key.value
        if name in new:
            _plan(source, child, old[name], new[name], mapping_member=True)
            continue
        key_start = key.start_mark.index
        start = source.start_line(key_start)
        prefix = source.text[start:key_start]
        end = source.past_line(_end(child))
        notes = source.notes(start, end)
        if prefix.strip():
            if not _SEQUENCE_PREFIX.fullmatch(prefix):
                raise _unsafe()
            # Keep the sequence marker when its first mapping key occupies the same line.
            first_break = _BREAK.search(source.text, key_start, end)
            source.edit(key_start, end, (first_break.group() if first_break else '') + notes)
        else:
            source.edit(start, end, notes)
    additions = {name: value for name, value in new.items() if name not in old}
    if additions:
        source.append_block(source.past_line(_end(node)), additions, node.value[0][0].start_mark.column)


def _flow_mapping(source, node, old, new):
    entries = node.value
    close = node.end_mark.index - 1
    trailing_comma = False
    kept = False
    for index, (key, child) in enumerate(entries):
        name = key.value
        end = _end(child)
        boundary = entries[index + 1][0].start_mark.index if index + 1 < len(entries) else close
        comma = source.comma_between(end, boundary)
        if name in new:
            _plan(source, child, old[name], new[name], flow=True, mapping_member=True)
            kept = True
            trailing_comma = comma is not None
        else:
            source.remove_flow_member(key.start_mark.index, end, comma)
    additions = {name: value for name, value in new.items() if name not in old}
    if additions:
        source.append_flow(close, additions, kept=kept, trailing_comma=trailing_comma)


def _patch_sequence(source, node, old, new):
    for child, previous, value in zip(node.value, old, new):
        _plan(source, child, previous, value, flow=node.flow_style)
    if not node.flow_style:
        if len(new) > len(old):
            source.append_block(source.past_line(_end(node)), new[len(old):], node.start_mark.column)
        return
    close = node.end_mark.index - 1
    if len(new) > len(old):
        trailing = bool(old) and source.comma_between(_end(node.value[-1]), close) is not None
        source.append_flow(close, new[len(old):], kept=bool(old), trailing_comma=trailing)
    for index in range(len(new), len(old)):
        child = node.value[index]
        end = _end(child)
        boundary = node.value[index + 1].start_mark.index if index + 1 < len(old) else close
        source.remove_flow_member(child.start_mark.index, end, source.comma_between(end, boundary))


def _plan(source, node, old, new, *, flow=False, mapping_member=False):
    if same_config_value(old, new):
        return
    if isinstance(node, MappingNode) and isinstance(new, dict):
        if node.flow_style:
            _flow_mapping(source, node, old, new)
            return
        if new:
            _block_mapping(source, node, old, new)
            return
    if isinstance(node, SequenceNode) and isinstance(new, list) and (node.flow_style or len(old) <= len(new)):
        _patch_sequence(source, node, old, new)
        return
    source.replace_value(node, new, flow=flow, mapping_member=mapping_member)


@sensitive_variables()
def patch_yaml(source: str, changes: dict[str, object], remove=()) -> str:
    """Apply native values and explicit removals to trusted dotted configuration paths."""
    current = load_yaml_mapping(source, max_bytes=_LIMIT)
    try:
        expected = _target(current, _operations(changes, remove))
        if same_config_value(current, expected):
            return source
        document = yaml.compose(source, Loader=yaml.SafeLoader)
        editor = _Source(source)
        if document is None:
            editor.append_block(len(source), expected, 0)
        else:
            _plan(editor, document, current, expected)
        result = editor.finish()
        if not same_config_value(expected, load_yaml_mapping(result, max_bytes=_LIMIT)):
            raise _unsafe()
        return result
    except ConfigYamlError:
        raise
    except (yaml.YAMLError, ValueError, TypeError, IndexError, RecursionError, OverflowError):
        raise _unsafe() from None
