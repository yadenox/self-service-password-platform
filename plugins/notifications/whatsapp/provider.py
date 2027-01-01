import re
from urllib.parse import urlencode

from apps.password_manager.office_notifications import OfficeMessageAdapter, OfficeMessageExtension

from apps.password_manager.office_message_providers._https import WHATSAPP_HOST, RequestFailure, matches, request_json


_PHONE = re.compile(r'\+[1-9][0-9]{1,14}')
_ID = re.compile(r'[1-9][0-9]{0,24}')
_TOKEN = re.compile(r'[A-Za-z0-9._~+/=-]{1,2048}')
_VERSION = re.compile(r'v[1-9][0-9]{0,2}\.[0-9]{1,2}')
_NAME = re.compile(r'[a-z0-9_]{1,512}')
_LANGUAGE = re.compile(r'[a-z]{2,3}(?:_[A-Za-z]{2,4})?')
_MESSAGE_ID = re.compile(r'wamid\.[A-Za-z0-9_+/=-]{1,512}')
_NOTICES = frozenset({'operation', 'security', 'expiry', 'expired', 'test'})


def _valid_templates(value):
    return (isinstance(value, dict) and bool(value) and value.keys() <= _NOTICES
            and all(isinstance(item, dict) and item.keys() == {'name', 'language'}
                    and matches(_NAME, item['name']) and matches(_LANGUAGE, item['language'])
                    for item in value.values()))


def _matching_asset(path, token, params, matches_asset):
    query = {**params, 'limit': 50}
    seen = set()
    for _ in range(10):
        result = request_json(WHATSAPP_HOST, f'{path}?{urlencode(query)}', token=token)
        assets = result.get('data')
        if not isinstance(assets, list) or not all(isinstance(asset, dict) for asset in assets):
            raise RequestFailure('invalid_response')
        for asset in assets:
            if matches_asset(asset):
                return asset
        paging = result.get('paging')
        if not isinstance(paging, dict) or not paging.get('next'):
            return None
        # A Graph API next URL may contain a token. Keep the known host and path and use only its cursor.
        cursors = paging.get('cursors')
        cursor = cursors.get('after') if isinstance(cursors, dict) else None
        if not matches(_TOKEN, cursor) or cursor in seen:
            raise RequestFailure('invalid_response')
        seen.add(cursor)
        query['after'] = cursor
    raise RequestFailure('invalid_response')


def _utility_template(item):
    if not item or item.get('status') != 'APPROVED' or item.get('category') != 'UTILITY':
        return False
    components = item.get('components')
    if not isinstance(components, list) or not 1 <= len(components) <= 3:
        return False
    seen = set()
    for part in components:
        if not isinstance(part, dict):
            return False
        kind, text = part.get('type'), part.get('text')
        if (kind not in ('BODY', 'FOOTER', 'HEADER') or kind in seen or not isinstance(text, str) or not text.strip()
                or '{{' in text or '}}' in text or (kind == 'HEADER' and part.get('format') != 'TEXT')):
            return False
        seen.add(kind)
    return 'BODY' in seen


def _send_outcome(result, recipient):
    contacts = result.get('contacts')
    messages = result.get('messages')
    if (result.get('messaging_product') != 'whatsapp' or not isinstance(contacts, list) or len(contacts) != 1
            or not isinstance(contacts[0], dict) or contacts[0].get('wa_id') != recipient[1:]
            or not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], dict)
            or not matches(_MESSAGE_ID, messages[0].get('id'))):
        return 'unknown', 'invalid_response'
    status = messages[0].get('message_status', 'accepted')
    if status == 'accepted':
        return 'accepted', ''
    if status in ('held_for_quality_assessment', 'paused'):
        return 'unknown', 'ambiguous'
    return 'unknown', 'invalid_response'


class WhatsAppMessageAdapter(OfficeMessageAdapter):
    message_extension = OfficeMessageExtension(
        recipient_pattern=_PHONE,
        field_validators={
            'waba_id': lambda value: value == '' or matches(_ID, value),
            'phone_number_id': lambda value: value == '' or matches(_ID, value),
            'api_version': lambda value: matches(_VERSION, value),
            'access_token': lambda value: matches(_TOKEN, value),
            'templates': _valid_templates,
        },
    )

    def deliver(self, recipient, message):
        return 'failed', 'configuration'

    def deliver_notice(self, recipient, message, *, notice):
        waba = self.credentials.get('waba_id')
        phone = self.credentials.get('phone_number_id')
        version = self.credentials.get('api_version', 'v27.0')
        token = self.credentials.get('access_token')
        templates = self.credentials.get('templates')
        if (not matches(_PHONE, recipient) or not all(matches(_ID, item) for item in (waba, phone))
                or not matches(_VERSION, version) or not matches(_TOKEN, token) or not _valid_templates(templates)
                or not isinstance(notice, str) or notice not in templates):
            return 'failed', 'configuration'
        template = templates[notice]
        name, language = template['name'], template['language']
        account_path = f'/{version}/{waba}'
        try:
            if not _matching_asset(f'{account_path}/phone_numbers', token, {'fields': 'id'},
                                   lambda entry: entry.get('id') == phone):
                return 'failed', 'rejected'
            approved = _matching_asset(f'{account_path}/message_templates', token, {
                'fields': 'name,language,status,category,components', 'name': name,
            }, lambda entry: entry.get('name') == name and entry.get('language') == language)
            if not _utility_template(approved):
                return 'failed', 'rejected'
        except RequestFailure as failure:
            return failure.outcome()

        try:
            result = request_json(WHATSAPP_HOST, f'/{version}/{phone}/messages', token=token, data={
                'messaging_product': 'whatsapp', 'recipient_type': 'individual', 'to': recipient, 'type': 'template',
                'template': {'name': name, 'language': {'code': language}},
            })
        except RequestFailure as failure:
            return failure.outcome(sending=True)
        return _send_outcome(result, recipient)
