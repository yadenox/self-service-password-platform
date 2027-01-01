from apps.password_manager.office_notifications import (
    MEMBER_ID, OfficeMessageExtension, OAuthOfficeMessageAdapter, _api_json,
)


class WeWorkMessageAdapter(OAuthOfficeMessageAdapter):
    message_extension = OfficeMessageExtension(
        recipient_pattern=MEMBER_ID,
        default_priority=10,
    )

    def _request_token(self):
        result = _api_json('qyapi.weixin.qq.com', '/cgi-bin/gettoken', query={
            'corpid': self.credentials['corp_id'], 'corpsecret': self.credentials['agent_secret'],
        })
        return result.get('errcode'), result.get('access_token'), result.get('expires_in')

    def _send_text(self, recipient, message, token):
        result = _api_json('qyapi.weixin.qq.com', '/cgi-bin/message/send', query={'access_token': token}, data={
            'touser': recipient, 'agentid': self.credentials['agent_id'], 'msgtype': 'text',
            'text': {'content': message},
        })
        code = result.get('errcode')
        if type(code) is not int:
            return 'unknown', 'invalid_response'
        if code != 0 or result.get('invaliduser') or result.get('unlicenseduser'):
            return 'failed', 'rejected'
        return 'accepted', ''
