# -*- coding: utf-8 -*-
"""飞书 OAuth 及通讯录身份查询。"""

from typing import Any, Dict, Optional, Tuple

from utils.config import get_config
from utils.config.authentication_schema import compatibility_credentials
from utils.logger_factory import get_logger
from utils.oauth.base_provider import BaseOAuthProvider
from utils.oauth.feishu_protocol import FeishuAPIClient as _FeishuAPIClient
from utils.oauth.feishu_protocol import _active, requests as requests
from utils.oauth.login import OAuthField, OAuthLogin, authorization_url
from utils.storage.memorystorage import get_token_storage

from .validation import validate_feishu_realm_config

logger = get_logger(__name__)


class FeishuAPIClient(_FeishuAPIClient):
    def __init__(self, app_id: str, app_secret: str):
        super().__init__(app_id, app_secret, token_storage=get_token_storage())


def _authorization(provider, home_url, redirect_uri, state, exchange):
    data = provider.get_auth_config(home_url, redirect_uri)
    return {**data, 'authorization_url': authorization_url(
        'https://accounts.feishu.cn/open-apis/authen/v1/authorize',
        client_id=data.get('app_id'), redirect_uri=redirect_uri, response_type='code', state=state,
    )}


class FeishuProvider(BaseOAuthProvider):
    office_client_markers = ('feishu', 'lark')
    login = OAuthLogin(
        label='飞书',
        required=(
            OAuthField('app_id', '应用 ID', 'FEISHU_APP_ID', application_id=True, kind='identifier'),
            OAuthField('app_secret', '应用 Secret', 'FEISHU_APP_SECRET'),
        ),
        active=_active,
        authorize=_authorization,
        identity_fields=('tenant_key',),
        validate_realm_config=validate_feishu_realm_config,
        require_callback_entry=False,
        validate_in_development=False,
    )
    config_extension = compatibility_credentials('feishu', login, source=__file__)

    def __init__(self):
        super().__init__()
        config = get_config().get_dict('oauth_providers.feishu')
        self._app_id = config.get('app_id', '')
        secret = config.get('app_secret', '')
        self._client = FeishuAPIClient(self._app_id, secret) if self._app_id and secret else None
        field = config.get('user_identifier_mapping') or 'open_id'
        self._user_identifier_field = {
            'openid': 'open_id',
            'unionid': 'union_id',
            'userid': 'user_id',
            'employeeno': 'employee_no',
        }.get(field.lower(), field.lower())

    @property
    def provider_name(self) -> str:
        return "飞书"

    @property
    def provider_type(self) -> str:
        return 'feishu'

    @property
    def corp_id(self) -> str:
        return self._app_id

    @property
    def app_id(self) -> str:
        return self._app_id

    def get_user_id_by_code(self, code: str) -> Tuple[bool, Optional[str]]:
        if self._client is None:
            return False, None
        try:
            user_info = self._client.get_user_info_by_code(code)
            identity = user_info.get(self._user_identifier_field)
            if isinstance(identity, str) and identity:
                return True, identity
        except Exception:
            logger.warning("[飞书] 授权码验证失败")
        return False, None

    def get_user_detail_by_user_id(self, user_id: str) -> Tuple[bool, Optional[Dict[str, Any]]]:
        if self._client is None:
            return False, None
        try:
            employee = self._client.get_employee(user_id)
            if employee.get('open_id') == user_id:
                return True, employee
        except Exception:
            logger.warning("[飞书] 通讯录成员状态读取失败")
        return False, None

    def get_user_detail(self, code: str, redirect_uri: str) -> Tuple[bool, Any, Optional[Dict[str, Any]]]:
        if self._client is None:
            return False, None, None
        try:
            login_user = self._client.get_user_info_by_code(code, redirect_uri)
            open_id = login_user.get('open_id')
            if not isinstance(open_id, str) or not open_id:
                return False, None, None
            success, employee = self.get_user_detail_by_user_id(open_id)
            if not success:
                return False, None, None

            user_info = {**login_user, **employee}
            user_info['status'] = employee.get('status')
            user_info['raw_data'] = login_user
            identity = user_info.get(self._user_identifier_field)
            if isinstance(identity, str) and identity:
                return True, identity, user_info
        except Exception:
            logger.warning("[飞书] OAuth 验证失败")
        return False, None, None
