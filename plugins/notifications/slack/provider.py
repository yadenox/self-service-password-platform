import re

from apps.password_manager.office_notifications import OfficeMessageAdapter, OfficeMessageExtension

from apps.password_manager.office_message_providers._https import SLACK_HOST, RequestFailure, matches, request_json


_USER_ID = re.compile(r'[UW][A-Z0-9]{1,127}')
_WORKSPACE_ID = re.compile(r'T[A-Z0-9]{1,63}')
_BOT_ID = re.compile(r'B[A-Z0-9]{1,63}')
_DM_ID = re.compile(r'D[A-Z0-9]{1,127}')
_BOT_TOKEN = re.compile(r'(?:xoxe\.)?xoxb-[A-Za-z0-9_-]{1,1014}')
_TIMESTAMP = re.compile(r'[0-9]{1,20}\.[0-9]{1,12}')
_UNCERTAIN_ERRORS = ('fatal_error', 'internal_error', 'request_timeout', 'service_unavailable')


def _slack_request(method, token, *, data=None, query=''):
    result = request_json(SLACK_HOST, f'/api/{method}{query}', token=token, data=data)
    if result.get('ok') is True:
        return result
    error = result.get('error')
    if result.get('ok') is False and isinstance(error, str) and error:
        if error in _UNCERTAIN_ERRORS:
            raise RequestFailure('transport', uncertain=True)
        raise RequestFailure('rejected')
    raise RequestFailure('invalid_response', uncertain=True)


class SlackMessageAdapter(OfficeMessageAdapter):
    message_extension = OfficeMessageExtension(
        recipient_pattern=_USER_ID,
        field_validators={
            'workspace_id': lambda value: value == '' or matches(_WORKSPACE_ID, value),
            'bot_token': lambda value: matches(_BOT_TOKEN, value),
        },
    )

    @staticmethod
    def _personal_conversation(workspace, token, recipient):
        identity = _slack_request('auth.test', token, data={})
        if (identity.get('team_id') != workspace or not matches(_BOT_ID, identity.get('bot_id'))
                or identity.get('is_enterprise_install') is True or identity.get('user_id') == recipient):
            raise RequestFailure('rejected')

        result = _slack_request('users.info', token, query=f'?user={recipient}')
        user = result.get('user')
        if (not isinstance(user, dict) or user.get('id') != recipient or user.get('team_id') != workspace
                or any(user.get(flag) is True for flag in ('is_stranger', 'is_external', 'deleted', 'is_bot',
                                                          'is_app_user', 'is_invited_user', 'is_profile_only_user'))):
            raise RequestFailure('rejected')

        result = _slack_request('conversations.open', token, data={'users': recipient, 'return_im': True})
        channel = result.get('channel')
        if (not isinstance(channel, dict) or not matches(_DM_ID, channel.get('id'))
                or channel.get('is_im') is not True or channel.get('user') != recipient):
            raise RequestFailure('invalid_response')
        return channel['id']

    def deliver(self, recipient, message):
        return self._deliver(recipient, {'text': message})

    def deliver_approval(self, recipient, message, label, url):
        # A Block Kit hyperlink needs no interactivity callback or approval payload.
        return self._deliver(recipient, {
            'text': f'{message}\n{label} {url}',
            'blocks': [
                {'type': 'section', 'text': {'type': 'plain_text', 'text': message}},
                {'type': 'section', 'text': {'type': 'mrkdwn', 'text': f'<{url}|{label}>'}},
            ],
        })

    def _deliver(self, recipient, message):
        token = self.credentials.get('bot_token')
        workspace = self.credentials.get('workspace_id')
        if (not matches(_USER_ID, recipient) or recipient == 'USLACKBOT'
                or not matches(_WORKSPACE_ID, workspace) or not matches(_BOT_TOKEN, token)):
            return 'failed', 'configuration'
        try:
            channel = self._personal_conversation(workspace, token, recipient)
        except RequestFailure as failure:
            return failure.outcome()

        try:
            result = _slack_request('chat.postMessage', token, data={
                'channel': channel, 'mrkdwn': False, 'unfurl_links': False, 'unfurl_media': False, **message,
            })
        except RequestFailure as failure:
            return failure.outcome(sending=True)
        if result.get('channel') == channel and matches(_TIMESTAMP, result.get('ts')):
            return 'accepted', ''
        return 'unknown', 'invalid_response'
