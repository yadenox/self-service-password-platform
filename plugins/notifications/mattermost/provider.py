import re

from apps.password_manager.office_notifications import OfficeMessageAdapter, OfficeMessageExtension

from apps.password_manager.office_message_providers._https import RequestFailure, matches, mattermost_endpoint, mattermost_json


_ID = re.compile(r'[a-z0-9]{26}')
_TOKEN = re.compile(r'[A-Za-z0-9._~+/=-]{1,1024}')


def _active_membership(server, token, team, user):
    result = mattermost_json(server, f'/api/v4/teams/{team}/members/{user}', token=token)
    return (result.get('team_id') == team and result.get('user_id') == user
            and result.get('delete_at') == 0 and result.get('scheme_guest') is not True)


def _direct_channel(server, token, team, bot_id, recipient):
    own = mattermost_json(server, '/api/v4/users/me', token=token)
    if own.get('id') != bot_id or own.get('is_bot') is not True or own.get('delete_at') != 0:
        raise RequestFailure('rejected')

    user = mattermost_json(server, f'/api/v4/users/{recipient}', token=token)
    roles = user.get('roles', '')
    if (user.get('id') != recipient or user.get('delete_at') != 0 or user.get('is_bot') is True
            or user.get('remote_id') or not isinstance(roles, str) or 'system_guest' in roles.split()):
        raise RequestFailure('rejected')
    if not all(_active_membership(server, token, team, user_id) for user_id in (bot_id, recipient)):
        raise RequestFailure('rejected')

    channel = mattermost_json(server, '/api/v4/channels/direct', token=token, data=[bot_id, recipient])
    channel_id = channel.get('id')
    if channel.get('type') != 'D' or not matches(_ID, channel_id) or channel.get('delete_at', 0) != 0:
        raise RequestFailure('invalid_response')
    members = mattermost_json(server, f'/api/v4/channels/{channel_id}/members?per_page=3',
                              token=token, response_type=list)
    if (len(members) != 2 or any(not isinstance(member, dict) or member.get('channel_id') != channel_id
                                or not matches(_ID, member.get('user_id')) for member in members)
            or {member['user_id'] for member in members} != {bot_id, recipient}):
        raise RequestFailure('invalid_response')
    return channel_id


class MattermostMessageAdapter(OfficeMessageAdapter):
    message_extension = OfficeMessageExtension(
        recipient_pattern=_ID,
        field_validators={
            'server_url': lambda value: value == '' or mattermost_endpoint(value) is not None,
            'team_id': lambda value: value == '' or matches(_ID, value),
            'bot_user_id': lambda value: value == '' or matches(_ID, value),
            'bot_token': lambda value: matches(_TOKEN, value),
        },
    )

    def deliver(self, recipient, message):
        server = self.credentials.get('server_url')
        team = self.credentials.get('team_id')
        bot_id = self.credentials.get('bot_user_id')
        token = self.credentials.get('bot_token')
        if (mattermost_endpoint(server) is None or not all(matches(_ID, item) for item in (team, bot_id, recipient))
                or bot_id == recipient or not matches(_TOKEN, token)):
            return 'failed', 'configuration'
        try:
            channel = _direct_channel(server, token, team, bot_id, recipient)
        except RequestFailure as failure:
            return failure.outcome()

        try:
            result = mattermost_json(server, '/api/v4/posts', token=token, data={
                'channel_id': channel, 'message': message,
            })
        except RequestFailure as failure:
            return failure.outcome(sending=True)
        if result.get('channel_id') == channel and result.get('user_id') == bot_id and matches(_ID, result.get('id')):
            return 'accepted', ''
        return 'unknown', 'invalid_response'
