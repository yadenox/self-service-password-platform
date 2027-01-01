import re
from urllib.parse import quote

from django.core.cache.backends.locmem import LocMemCache

from apps.password_manager.office_notifications import OfficeMessageAdapter, OfficeMessageExtension

from apps.password_manager.office_message_providers._https import ENTRA_HOST, TEAMS_HOST, RequestFailure, matches, request_json


_GUID = re.compile(r'[A-Fa-f0-9]{8}(?:-[A-Fa-f0-9]{4}){3}-[A-Fa-f0-9]{12}')
_SECRET = re.compile(r'[\x21-\x7e]{1,512}')
_ACCESS_TOKEN = re.compile(r'[A-Za-z0-9._~+/=-]{1,8192}')
_PERSONAL_ID = re.compile(r'a:[A-Za-z0-9_-]{1,510}')
_ACTIVITY_ID = re.compile(r'[\x21-\x7e]{1,512}')
_SERVICE_SEGMENT = r'[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,62}[A-Za-z0-9])?'
_SERVICE_URL = re.compile(rf'https://{re.escape(TEAMS_HOST)}/(?P<route>{_SERVICE_SEGMENT}'
                          rf'(?:/{_SERVICE_SEGMENT}){{0,3}})/?')
_CONNECTOR_SCOPE = 'https://api.botframework.com/.default'
# Cache only provider-issued personal conversation routes, scoped to the app and tenant.
_CONVERSATIONS = LocMemCache('sspp-office-teams-conversations', {'TIMEOUT': 86400, 'OPTIONS': {'MAX_ENTRIES': 4096}})


def _connector_token(tenant_id, app_id, secret):
    result = request_json(ENTRA_HOST, f'/{tenant_id}/oauth2/v2.0/token', form={
        'grant_type': 'client_credentials', 'client_id': app_id, 'client_secret': secret, 'scope': _CONNECTOR_SCOPE,
    })
    token = result.get('access_token')
    token_type = result.get('token_type')
    if not isinstance(token_type, str) or token_type.lower() != 'bearer' or not matches(_ACCESS_TOKEN, token):
        raise RequestFailure('invalid_response')
    return token


def _personal_route(tenant_id, app_id, recipient, token):
    result = request_json(TEAMS_HOST, '/teams/v3/conversations', token=token, data={
        'isGroup': False, 'bot': {'id': f'28:{app_id}'}, 'members': [{'id': recipient}],
        'tenantId': tenant_id, 'channelData': {'tenant': {'id': tenant_id}},
    })
    conversation_id = result.get('id')
    service_url = result.get('serviceUrl')
    if not matches(_PERSONAL_ID, conversation_id):
        raise RequestFailure('invalid_response')
    route = 'teams'
    if service_url is not None:
        service = _SERVICE_URL.fullmatch(service_url) if isinstance(service_url, str) else None
        if not service:
            raise RequestFailure('invalid_response')
        route = service.group('route')
    return f'/{route}/v3/conversations/{quote(conversation_id, safe="")}/activities'


class TeamsMessageAdapter(OfficeMessageAdapter):
    message_extension = OfficeMessageExtension(
        case_insensitive_recipient=True,
        recipient_pattern=_GUID,
        field_validators={
            'tenant_id': lambda value: value == '' or matches(_GUID, value),
            'app_id': lambda value: value == '' or matches(_GUID, value),
            'client_secret': lambda value: matches(_SECRET, value),
        },
    )

    def deliver(self, recipient, message):
        return self._deliver(recipient, {'text': message, 'textFormat': 'plain'})

    def deliver_approval(self, recipient, message, label, url):
        return self._deliver(recipient, {
            'summary': message,
            'attachments': [{
                'contentType': 'application/vnd.microsoft.card.adaptive',
                'content': {
                    '$schema': 'https://adaptivecards.io/schemas/adaptive-card.json',
                    'type': 'AdaptiveCard',
                    'version': '1.0',
                    'body': [{'type': 'TextBlock', 'text': message, 'wrap': True}],
                    'actions': [{'type': 'Action.OpenUrl', 'title': label, 'url': url}],
                },
            }],
        })

    def _deliver(self, recipient, message):
        tenant_id = self.credentials.get('tenant_id')
        app_id = self.credentials.get('app_id')
        secret = self.credentials.get('client_secret')
        if not all(matches(_GUID, value) for value in (tenant_id, app_id, recipient)) or not matches(_SECRET, secret):
            return 'failed', 'configuration'
        tenant_id, app_id, recipient = tenant_id.lower(), app_id.lower(), recipient.lower()
        cache_key = f'{tenant_id}:{app_id}:{recipient}'
        try:
            token = _connector_token(tenant_id, app_id, secret)
            route = _CONVERSATIONS.get(cache_key)
            if route is None:
                route = _personal_route(tenant_id, app_id, recipient, token)
                _CONVERSATIONS.set(cache_key, route)
        except RequestFailure as failure:
            return failure.outcome()

        try:
            result = request_json(TEAMS_HOST, route, token=token, data={
                'type': 'message', **message,
            })
        except RequestFailure as failure:
            if failure.status in (403, 404):
                _CONVERSATIONS.delete(cache_key)
            return failure.outcome(sending=True)
        if matches(_ACTIVITY_ID, result.get('id')):
            return 'accepted', ''
        return 'unknown', 'invalid_response'
