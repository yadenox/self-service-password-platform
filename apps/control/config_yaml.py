"""Bounded YAML input for administrative configuration editors."""

import yaml
from django.views.decorators.debug import sensitive_variables

from utils.config.managed import normalize_editor_value, same_config_value
from utils.config.yaml_input import MAX_YAML_BYTES, ConfigYamlError, load_yaml_mapping


_YAML_TAG = 'tag:yaml.org,2002:'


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
