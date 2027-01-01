#!/usr/bin/env python3
"""Build an uploadable Microsoft Teams personal app package without network access."""

import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile


SCHEMA_VERSION = '1.17'
DIRECTORY = Path(__file__).resolve().parent
ICONS = {'color': 'color.png', 'outline': 'outline.png'}
_DNS_NAME = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?')
LABELS = {
    'en': (
        'Account Self-Service', 'Open the employee service center in your browser.',
        'Open the employee service center and sign in with your organization’s Microsoft Entra ID account.',
    ),
    'zh-hans': (
        '账号自助服务', '在浏览器中打开员工服务中心。',
        '打开员工服务中心，使用组织的 Microsoft Entra ID 账号登录。',
    ),
}


def _https_url(value):
    if not value or len(value) > 2048 or any(character.isspace() or ord(character) < 32 for character in value):
        raise ValueError('Use a complete HTTPS URL.')
    url = urlsplit(value)
    if (url.scheme != 'https' or not url.hostname or url.username is not None or url.port == 0
            or '\\' in value):
        raise ValueError('Use an HTTPS URL with a hostname and no credentials.')
    return url


def _guid(value):
    guid = UUID(value)
    if not guid.int:
        raise ValueError('App IDs must be nonzero GUIDs.')
    return str(guid)


def manifest(*, origin, app_id, developer_name, privacy_url, terms_url, realm=None,
             bot_id=None, version='1.0.0', language='en'):
    site = _https_url(origin)
    hostname = site.hostname
    if (site.path not in ('', '/') or '#' in origin or '?' in origin
            or len(hostname) > 253 or not _DNS_NAME.fullmatch(hostname)):
        raise ValueError('The portal origin must be a bare HTTPS origin with a DNS name.')
    _https_url(privacy_url)
    _https_url(terms_url)
    if not developer_name.strip() or len(developer_name) > 32 or not developer_name.isprintable():
        raise ValueError('Provide a developer name of up to 32 characters.')
    if re.fullmatch(r'(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}', version) is None or len(version) > 32:
        raise ValueError('Use a version in MAJOR.MINOR.PATCH format.')
    if realm is not None and re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,62}', realm) is None:
        raise ValueError('Use a valid directory realm key.')

    authority = f'{hostname}:{site.port}' if site.port not in (None, 443) else hostname
    base = f'https://{authority}'
    realm_query = {'realm': realm} if realm else {}
    entry = f'{base}/integrations/teams/'
    if realm_query:
        entry += '?' + urlencode(realm_query)
    name, short, full = LABELS[language]
    result = {
        '$schema': f'https://developer.microsoft.com/json-schemas/teams/v{SCHEMA_VERSION}/MicrosoftTeams.schema.json',
        'manifestVersion': SCHEMA_VERSION,
        'version': version,
        'id': _guid(app_id),
        'developer': {
            'name': developer_name, 'websiteUrl': f'{base}/', 'privacyUrl': privacy_url, 'termsOfUseUrl': terms_url,
        },
        'name': {'short': name, 'full': name},
        'description': {'short': short, 'full': full},
        'accentColor': '#1559CC',
        'icons': dict(ICONS),
        'staticTabs': [{
            'entityId': 'employee-services', 'name': name, 'contentUrl': entry, 'scopes': ['personal'],
            'websiteUrl': f'{base}/auth?' + urlencode({'provider': 'entra', 'next': 'serviceCenter', **realm_query}),
        }],
        'defaultInstallScope': 'personal',
        'devicePermissions': ['openExternal'],
        'validDomains': [hostname],
    }
    if bot_id is not None:
        result['bots'] = [{'botId': _guid(bot_id), 'scopes': ['personal'], 'isNotificationOnly': True}]
    return result


def write_package(output, manifest_data):
    assets = {filename: (DIRECTORY / filename).read_bytes() for filename in ICONS.values()}
    with ZipFile(output, 'x', compression=ZIP_DEFLATED) as package:
        package.writestr('manifest.json', json.dumps(manifest_data, indent=2, ensure_ascii=False) + '\n')
        for filename, data in assets.items():
            package.writestr(filename, data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--origin', required=True, help='Public HTTPS origin of the employee portal')
    parser.add_argument('--app-id', required=True, help='The stable Teams app GUID')
    parser.add_argument('--developer-name', required=True, help='Organization name for the Teams app catalog')
    parser.add_argument('--privacy-url', required=True, help='Organization privacy policy HTTPS URL')
    parser.add_argument('--terms-url', required=True, help='Organization terms of use HTTPS URL')
    parser.add_argument('--realm', help='Directory realm key, required on multi-realm deployments')
    parser.add_argument('--bot-id', help='Optional Microsoft App ID of the registered notification bot')
    parser.add_argument('--version', default='1.0.0', help='Teams manifest package version')
    parser.add_argument('--language', choices=LABELS, default='en', help='Language for the Teams catalog entry')
    parser.add_argument('--output', required=True, type=Path, help='Path for the new Teams app ZIP')
    options = vars(parser.parse_args())
    output = options.pop('output')
    try:
        write_package(output, manifest(**options))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
