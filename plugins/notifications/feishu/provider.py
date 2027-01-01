import json
import re

from apps.password_manager.office_notifications import (
    OfficeMessageExtension, OAuthOfficeMessageAdapter, _api_json, _response_outcome,
)


class FeishuMessageAdapter(OAuthOfficeMessageAdapter):
    message_extension = OfficeMessageExtension(
        recipient_pattern=re.compile(r'ou_[A-Za-z0-9_-]{1,125}\Z'),
        default_priority=30,
    )

    def _request_token(self):
        result = _api_json('open.feishu.cn', '/open-apis/auth/v3/tenant_access_token/internal', data={
            'app_id': self.credentials['app_id'], 'app_secret': self.credentials['app_secret'],
        })
        return result.get('code'), result.get('tenant_access_token'), result.get('expire')

    def _send_text(self, recipient, message, token):
        result = _api_json(
            'open.feishu.cn', '/open-apis/im/v1/messages', query={'receive_id_type': 'open_id'}, access_token=token,
            data={
                'receive_id': recipient,
                'msg_type': 'text',
                'content': json.dumps({'text': message}, ensure_ascii=False),
            },
        )
        data = result.get('data')
        message_id = data.get('message_id') if isinstance(data, dict) else None
        return _response_outcome(result.get('code'), isinstance(message_id, str) and bool(message_id.strip()))
