"""Prepare presentation-only data for the browser's local brand preview."""

from django.utils.translation import gettext, gettext_lazy

from utils.config.managed import describe_managed_fields
from utils.config.realms import use_realm


SITE_BRAND_GROUP = '站点与品牌'
_SECTIONS = (
    (gettext_lazy('服务名称与组织'), ('title_mode', 'name', 'organization')),
    (gettext_lazy('标识与主题'), ('logo', 'favicon', 'theme.')),
    (gettext_lazy('账号展示'), ('account.',)),
    (gettext_lazy('办公应用内设置'), ('office_client.',)),
    (gettext_lazy('帮助与页脚'), ('support.', 'footer.')),
)
_PREVIEW_KEYS = frozenset({
    'title_mode', 'name', 'organization', 'logo', 'favicon', 'theme.primary_color', 'theme.background_color',
    'theme.border_radius', 'account.display_name', 'account.domain_display', 'account.username_format',
    'account.show_login_method', 'office_client.show_switch_account', 'office_client.show_logout',
    'support.name', 'support.email', 'support.phone', 'footer.copyright', 'app.title',
})


def _field_key(path, prefix):
    if path.startswith(f'{prefix}.'):
        return path[len(prefix) + 1:]
    return path


def _public_values(rows, prefix):
    return {
        key: row['value']
        for row in rows
        if not row['secret'] and (key := _field_key(row['path'], prefix)) in _PREVIEW_KEYS
    }


def _sections(edit_fields, prefix):
    groups = {title: [] for title, _ in _SECTIONS}
    other = []
    for row in edit_fields:
        key = _field_key(row['field'].name, prefix)
        for title, fields in _SECTIONS:
            if any(key == field or (field.endswith('.') and key.startswith(field)) for field in fields):
                groups[title].append(row)
                break
        else:
            other.append(row)
    if other:
        groups[gettext('站点入口')] = other
    return [{'label': title, 'fields': rows} for title, rows in groups.items() if rows]


def brand_editor_context(baseline, descriptions, overrides, group, edit_fields):
    realms = baseline.realm_names()
    realm = next((name for name in realms if group == f'目录域 {name} · 品牌'), None) if baseline.has_realms else None
    if group != SITE_BRAND_GROUP and realm is None:
        return {}

    prefix = f'realms.{realm}.branding' if realm else 'branding'
    current = [item for item in descriptions if item['group'] == group]
    site = [item for item in descriptions if item['group'] == SITE_BRAND_GROUP]
    paths = {item['path'] for item in current}
    restored = current
    if paths.intersection(overrides):
        remaining = {path: value for path, value in overrides.items() if path not in paths}
        restored = [item for item in describe_managed_fields(baseline, remaining) if item['group'] == group]
    organization_path = f'{prefix}.organization'
    yaml_organization = baseline.get(organization_path) if realm else ''
    effective_organization = overrides.get(organization_path, yaml_organization) if realm else ''
    with use_realm(realm or realms[0], config=baseline):
        directory_type = baseline.get('ldap.type', 'ad')

    return {
        'sections': _sections(edit_fields, prefix),
        'preview': {
            'prefix': prefix,
            'hasRealm': realm is not None,
            'multipleRealms': len(realms) > 1,
            'ownsOrganization': bool(isinstance(effective_organization, str) and effective_organization.strip()),
            'restoresOrganization': bool(isinstance(yaml_organization, str) and yaml_organization.strip()),
            'directoryType': 'openldap' if directory_type == 'openldap' else 'ad',
            'current': _public_values(current, prefix),
            'restored': _public_values(restored, prefix),
            'site': _public_values(site, 'branding'),
        },
    }
