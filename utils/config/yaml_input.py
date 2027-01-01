"""Load deployment YAML without exposing invalid configuration values in errors."""

import math

import yaml
from django.views.decorators.debug import sensitive_variables
from yaml.events import AliasEvent
from yaml.nodes import MappingNode, ScalarNode


MAX_YAML_BYTES = 128 * 1024
MAX_NATIVE_YAML_BYTES = 512 * 1024
_YAML_TAG = 'tag:yaml.org,2002:'
_SAFE_TAGS = frozenset(f'{_YAML_TAG}{name}' for name in ('str', 'int', 'bool', 'float', 'null', 'map', 'seq'))


class ConfigYamlError(ValueError):
    """An error with a fixed message safe for the configuration page."""


def _duplicate_key(node):
    return ConfigYamlError(f'YAML 包含重复的映射键。请检查第 {node.start_mark.line + 1} 行。')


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
                raise _duplicate_key(key_node)
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping

    def construct_object(self, node, deep=False):
        value = super().construct_object(node, deep=deep)
        if type(value) is float and not math.isfinite(value):
            raise ConfigYamlError('YAML 数值必须为有限值。')
        return value


class _DeploymentLoader(yaml.SafeLoader):
    def compose_mapping_node(self, anchor):
        # Check the explicit keys before SafeLoader applies merges and their precedence.
        node = super().compose_mapping_node(anchor)
        seen = set()
        for key, _ in node.value:
            if not isinstance(key, ScalarNode):
                continue
            if key.tag == _YAML_TAG + 'merge':
                value = (_YAML_TAG, 'merge')
            else:
                value = self.construct_object(key)
            if value in seen:
                raise _duplicate_key(key)
            seen.add(value)
        return node


@sensitive_variables()
def _read_mapping(loader_type, text, *, allow_empty, **options):
    try:
        loader = loader_type(text, **options)
        try:
            node = loader.get_single_node()
            if node is None and allow_empty:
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


@sensitive_variables()
def load_yaml_mapping(text, *, max_bytes=MAX_YAML_BYTES, max_depth=20, max_nodes=10000):
    """Load one plain YAML mapping and preserve the text of any environment placeholders."""
    if not isinstance(text, str) or len(text) > max_bytes:
        raise ConfigYamlError('YAML 内容超出大小限制。')
    try:
        size = len(text.encode('utf-8'))
    except UnicodeEncodeError:
        raise ConfigYamlError('YAML 文档格式无效，请检查语法和数据类型。') from None
    if size > max_bytes:
        raise ConfigYamlError('YAML 内容超出大小限制。')
    return _read_mapping(_ConfigLoader, text, allow_empty=True, max_depth=max_depth, max_nodes=max_nodes)


def load_deployment_yaml(text):
    """Load an existing deployment and retain SafeLoader's legacy alias and merge behavior."""
    return _read_mapping(_DeploymentLoader, text, allow_empty=False)
