"""Read field help from the shipped sample, never from an operator's file."""
import re
from functools import lru_cache
from pathlib import Path

import yaml
from django.utils.translation import get_language, gettext

from .config_text import builtin_field, field_help, field_label


EXAMPLE = Path(__file__).resolve().parents[2] / 'conf' / 'config.yaml.example'
ENGLISH_EXAMPLE = EXAMPLE.with_name('config.en.yaml.example')
_COMMENT_BOUNDARY = re.compile(r'^\s*(?:[-=]{3,}|[a-z_][a-z0-9_.-]*:(?:\s|$))')


def example_path(language):
    return ENGLISH_EXAMPLE if language == 'en' else EXAMPLE


def _entries(node, prefix=''):
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            path = prefix + key.value
            yield path, key, value
            yield from _entries(value, path + '.')


def _leading_note(lines, mark):
    """A note is a contiguous block at the key's own indentation."""
    prefix = ' ' * mark.column + '#'
    parts = []
    for i in range(mark.line - 1, -1, -1):
        if not lines[i].startswith(prefix):
            break
        part = lines[i][len(prefix):].removeprefix(' ').rstrip()
        # Commented-out settings use lowercase keys. Keep headings such as "Default:".
        if _COMMENT_BOUNDARY.match(part):
            break
        parts.append(part)
    return '\n'.join(reversed(parts)).strip()


@lru_cache(maxsize=2)
def _example_notes(source):
    """Use inline help first, otherwise take only the block immediately above a field."""
    try:
        text = source.read_text(encoding='utf-8')
        tree = yaml.compose(text, Loader=yaml.SafeLoader)
    except (OSError, UnicodeError, yaml.YAMLError):
        return {}
    lines = text.splitlines()
    result = {}
    for path, key, value in _entries(tree):
        end = value.end_mark if value.end_mark.line == key.start_mark.line else key.end_mark
        tail = lines[end.line][end.column:].lstrip(' :')
        if tail.startswith('#'):
            result[path] = tail[1:].strip()
        elif not isinstance(value, yaml.MappingNode):
            note = _leading_note(lines, key.start_mark)
            if note:
                result[path] = note
    return result


def example_notes(language='zh-hans'):
    return _example_notes(example_path(language))


def display_example_notes():
    return example_notes(get_language()).copy()


def base_path(path):
    if not path.startswith('realms.'):
        return path
    field = path.split('.', 2)[-1]
    return 'auth.' + field if field in ('directory_login', 'providers') else field


def field_hint(field):
    path = base_path(field['path'])
    note = example_notes().get(path, '')
    if not note and field.get('secret'):
        note = '填写本应用的凭据或环境变量引用，示例留空。'
    if not note:
        note = field.get('label', '')
        if (path == 'login.order' or path.startswith(('extensions.', 'sms.'))) and field.get('help_text'):
            note += '。' + ' '.join(field['help_text'].split())
    choices = [str(key) for key, _ in field.get('choices', ())]
    if choices and not all(key in note for key in choices):
        note += ' 可选值为 ' + '、'.join(choices) + '。'
    return note.strip()


def display_field_hint(field):
    """Provide editor guidance separately from the example and saved YAML."""
    if get_language() != 'en' or not builtin_field(field['path']):
        return field_hint(field)
    note = field_help(field)
    sample_note = example_notes('en').get(base_path(field['path']), '')
    if sample_note and sample_note != note:
        note = '\n\n'.join(filter(None, (note, sample_note)))
    note = note or field_label(field)
    if field['path'] == 'notifications.expiry.schedule.time' and 'HH:MM' not in note:
        note = f"{note}. {gettext('使用 24 小时制 HH:MM。')}"
    choices = [str(key) for key, _ in field.get('choices', ())]
    if choices and not all(key in note for key in choices):
        note += ' ' + gettext('可填写 %(choices)s。') % {'choices': gettext('、').join(choices)}
    return note


def layout_example(text, prefix=''):
    """Expand generated field notes only after choosing which keys to insert.

    Round-trip parsers can attach a leading comment to the preceding YAML key.
    This runs exclusively on generated snippets, never on the user's document.
    """
    notes = example_notes()
    lines = text.split('\n')
    for path, key, value in _entries(yaml.compose(text, Loader=yaml.SafeLoader), prefix):
        note = notes.get(base_path(path), '')
        if '\n' not in note:
            continue
        index = key.start_mark.line
        marker = '# ' + ' '.join(note.splitlines())
        content, sep, extra = lines[index].partition(marker)
        if not sep or len(content) < key.end_mark.column:
            continue  # Respect any adapter's own example text.
        if (isinstance(value, yaml.ScalarNode) and value.style is None
                and value.tag == 'tag:yaml.org,2002:str' and re.fullmatch(r'\d\d:\d\d', value.value)):
            content = content[:value.start_mark.column] + "'" + value.value + "'"
        extra = extra.strip()
        indent = ' ' * key.start_mark.column
        comments = note.splitlines() + ([extra] if extra else [])
        lines[index] = '\n'.join([(indent + '# ' + part).rstrip() for part in comments] + [content.rstrip()])
    return '\n'.join(lines)


def validation_hint(text, error, fields=()):
    # The bounded loader already checked this text. Never echo exception details,
    # environment expansions, or a parser excerpt containing nearby credentials.
    path = error.field
    lines = {key: node.start_mark.line + 1 for key, node, _ in
             _entries(yaml.compose(text, Loader=yaml.SafeLoader))}
    parent = path
    while parent and parent not in lines:
        parent = parent.rpartition('.')[0]
    location = ''
    if parent:
        if parent == path:
            location = gettext('第 %(line)d 行，') % {'line': lines[parent]}
        else:
            location = gettext('第 %(line)d 行的 %(parent)s 下，') % {'line': lines[parent], 'parent': parent}
    field = next((item for item in fields if item['path'] == path), None)
    note = display_field_hint(field) if field else example_notes(get_language()).get(base_path(path), '')
    if error.detail in ('此项必须为映射', '此项必须为布尔值', '此项必须为非空字符串', '此项必须为正整数',
                        '此项必须为不小于 1 的整数', 'tenant_claim 和 tenant_value 必须同时填写',
                        '请填写至少一个完整邮箱域名', '请选择 client_secret_basic 或 client_secret_post',
                        '此项必须为 HTTPS URL，且不得包含凭据、查询参数或片段'):
        note = gettext(error.detail + '。') + note
    return (gettext('%(location)s配置项 %(path)s 未通过启动校验。%(note)s') % {
        'location': location, 'path': path, 'note': note,
    }).rstrip()
