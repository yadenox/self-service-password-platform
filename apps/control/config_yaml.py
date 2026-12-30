"""Bounded YAML input for administrative configuration editors."""

import math

import yaml
from django.views.decorators.debug import sensitive_variables
from yaml.events import AliasEvent
from yaml.nodes import MappingNode

from utils.config.managed import normalize_editor_value, same_config_value


MAX_YAML_BYTES = 128 * 1024
_YAML_TAG = 'tag:yaml.org,2002:'
_SAFE_TAGS = frozenset(f'{_YAML_TAG}{name}' for name in ('str', 'int', 'bool', 'float', 'null', 'map', 'seq'))


class ConfigYamlError(ValueError):
    """An error with a fixed message safe for the configuration page."""


class _ConfigLoader(yaml.SafeLoader):
    def __init__(self, text, *, max_depth, max_nodes):
        super().__init__(text)
        self.max_depth = max_depth
        self.max_nodes = max_nodes
        self.depth = 0
        self.node_count = 0

    def compose_document(self):
        event = self.peek_event()
        if event.version is not None or event.tags:
            raise ConfigYamlError('请提交不带 YAML 指令的配置文档。')
        return super().compose_document()

    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, AliasEvent) or getattr(event, 'anchor', None):
            raise ConfigYamlError('YAML 中请直接填写值。锚点和别名不可用。')
        self.node_count += 1
        if self.depth >= self.max_depth or self.node_count > self.max_nodes:
            raise ConfigYamlError('YAML 结构超出限制，请缩小编辑范围。')
        self.depth += 1
        try:
            node = super().compose_node(parent, index)
        finally:
            self.depth -= 1
        if node.tag not in _SAFE_TAGS:
            raise ConfigYamlError('YAML 中请使用常规文本、数字、布尔值、列表和映射。')
        return node

    def construct_mapping(self, node, deep=False):
        mapping = {}
        for key_node, value_node in node.value:
            if key_node.tag != _YAML_TAG + 'str':
                raise ConfigYamlError('YAML 映射键必须为文本。')
            key = self.construct_object(key_node, deep=deep)
            if key in mapping:
                raise ConfigYamlError(f'YAML 包含重复的映射键。请检查第 {key_node.start_mark.line + 1} 行。')
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping

    def construct_object(self, node, deep=False):
        value = super().construct_object(node, deep=deep)
        if type(value) is float and not math.isfinite(value):
            raise ConfigYamlError('YAML 数值必须为有限值。')
        return value


@sensitive_variables()
def load_yaml_mapping(text, *, max_bytes=MAX_YAML_BYTES, max_depth=20, max_nodes=10000):
    """Load one plain YAML mapping and preserve the text of any environment placeholders."""
    try:
        if not isinstance(text, str) or len(text) > max_bytes or len(text.encode('utf-8')) > max_bytes:
            raise ConfigYamlError('YAML 内容超出大小限制。')
        loader = _ConfigLoader(text, max_depth=max_depth, max_nodes=max_nodes)
        try:
            node = loader.get_single_node()
            if node is None:
                return {}
            if not isinstance(node, MappingNode):
                raise ConfigYamlError('请提交单个顶层为映射的 YAML 文档。')
            return loader.construct_document(node)
        finally:
            loader.dispose()
    except ConfigYamlError:
        raise
    except yaml.YAMLError as error:
        mark = getattr(error, 'problem_mark', None)
        if mark is not None:
            raise ConfigYamlError(f'YAML 第 {mark.line + 1} 行第 {mark.column + 1} 列附近格式无效。') from None
        raise ConfigYamlError('YAML 文档格式无效，请检查语法和数据类型。') from None
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ConfigYamlError('YAML 文档格式无效，请检查语法和数据类型。') from None


def yaml_fields(descriptions):
    return {item['path']: item for item in descriptions if not item['secret'] and not item['read_only']}


class _ConfigDumper(yaml.SafeDumper):
    def represent_str(self, value):
        # Keep inline notes outside multiline strings and control characters.
        style = '"' if not value.isprintable() else None
        return self.represent_scalar(_YAML_TAG + 'str', value, style=style)

    def ignore_aliases(self, data):
        return True


_ConfigDumper.add_representer(str, _ConfigDumper.represent_str)


def _field_note(item):
    parts = [item['label']]
    if item.get('choices'):
        parts.append('可选 ' + '、'.join(str(key) for key, _ in item['choices']))
    if item.get('help_text'):
        parts.append(item['help_text'])
    return '。'.join(' '.join(part.split()) for part in parts)


def dump_managed_yaml(descriptions, *, example=False, note=_field_note):
    """Render explicit public values or a separate example with field guidance."""
    from utils.ldap.factory import LDAPFactory

    descriptions = tuple(descriptions)
    root = {}
    leaves = {}

    # Register all installed adapters so a single draft can change the type and its TLS settings.
    # Render just the selected adapter, including when the selection comes from a draft.
    types = {item['path'].removesuffix('.type'): item['value'] for item in descriptions
             if item['path'] == 'ldap.type' or item['path'].startswith('realms.') and item['path'].endswith('.ldap.type')}
    for item in descriptions:
        if item['secret'] or item['read_only']:
            continue
        if not example and (item.get('source') in ('default', 'unset', 'inherited') or item['value'] is None):
            continue
        keys = tuple(item['path'].split('.'))
        index = 2 if keys[0] == 'realms' else 0
        if len(keys) > index + 1 and keys[index] == 'ldap':
            selected = types.get('.'.join(keys[:index + 1]))
            key = keys[index + 1]
            adapter = LDAPFactory.adapter_type(selected)
            if adapter and (key in LDAPFactory.get_supported_types() and key != selected
                            or key == 'domain' and not adapter.requires_domain
                            or key == 'groups_base_dn' and selected != 'openldap'):
                continue
        leaves[keys] = item
        node = root
        for key in keys:
            node = node.setdefault(key, {})

    def render(node, prefix=()):
        for key, children in node.items():
            path = prefix + (key,)
            if path in leaves:
                item = leaves[path]
                value = item.get('default') if example else item['value']
                if value is None:
                    value = {'integer': 0, 'boolean': False, 'choices': [], 'string_list': [],
                             'integer_list': [], 'json': {}}.get(item['kind'], '')
                block = yaml.dump({key: value}, Dumper=_ConfigDumper, allow_unicode=True,
                                  sort_keys=False, width=MAX_YAML_BYTES).rstrip('\n').split('\n')
                if example:
                    block[0] += '  # ' + ' '.join(note(item).splitlines())
                yield from block
            else:
                yield yaml.safe_dump(key, allow_unicode=True).splitlines()[0] + ':'
                yield from ('  ' + line for line in render(children, path))

    return ''.join(line + '\n' for line in render(root))


@sensitive_variables()
def parse_managed_yaml(text, descriptions):
    """Return only explicitly supplied changes in the selected editing scope."""
    public = yaml_fields(descriptions)
    prefixes = {path[:index] for path in public for index, char in enumerate(path) if char == '.'}
    pending = [('', load_yaml_mapping(text))]
    changes = {}
    while pending:
        prefix, section = pending.pop()
        for name, value in section.items():
            path = f'{prefix}.{name}' if prefix else name
            if '.' not in name and path in public:
                item = public[path]
                original = item['value']
                implicit = item.get('source') == 'default'
                if value is not None and not implicit and same_config_value(value, original):
                    continue
                if item.get('editor') == 'recovery_policy':
                    original = normalize_editor_value(item, original)
                value = normalize_editor_value(item, value)
                if implicit or value is None or not same_config_value(value, original):
                    changes[path] = value
            elif '.' not in name and path in prefixes and isinstance(value, dict):
                pending.append((path, value))
            else:
                raise ConfigYamlError('YAML 包含此范围之外或不支持在 YAML 中编辑的字段。')
    return changes
