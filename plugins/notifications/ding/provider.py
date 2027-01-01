from apps.password_manager.office_notifications import (
    MEMBER_ID, OfficeMessageExtension, OAuthOfficeMessageAdapter, _api_json, _response_outcome,
)


class DingTalkMessageAdapter(OAuthOfficeMessageAdapter):
    message_extension = OfficeMessageExtension(
        recipient_pattern=MEMBER_ID,
        default_priority=20,
    )

    def _request_token(self):
        result = _api_json('oapi.dingtalk.com', '/gettoken', query={
            'appkey': self.credentials['app_key'], 'appsecret': self.credentials['app_secret'],
        })
        return result.get('errcode'), result.get('access_token'), result.get('expires_in')

    def _send_text(self, recipient, message, token):
        result = _api_json(
            'oapi.dingtalk.com', '/topapi/message/corpconversation/asyncsend_v2', query={'access_token': token},
            data={
                'agent_id': self.credentials['app_id'], 'userid_list': recipient, 'to_all_user': False,
                'msg': {'msgtype': 'text', 'text': {'content': message}},
            },
        )
        task_id = result.get('task_id')
        return _response_outcome(result.get('errcode'), type(task_id) is int and task_id > 0)
