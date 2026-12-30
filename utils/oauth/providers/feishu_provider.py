# -*- coding: utf-8 -*-
"""飞书 OAuth 及通讯录身份查询。"""

from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote

import requests

from utils.config import get_config
from utils.config.managed import ManagedField
from utils.logger_factory import get_logger
from utils.oauth.base_provider import BaseOAuthProvider, token_cache_namespace
from utils.oauth.login import OAuthField, OAuthLogin, authorization_url
from utils.proxy_manager import get_proxies
from utils.storage.memorystorage import get_token_storage

logger = get_logger(__name__)


class FeishuAPIClient:
    BASE_URL = 'https://open.feishu.cn/open-apis'

    def __init__(self, app_id: str, app_secret: str):
        self.app_id = app_id
        self.app_secret = app_secret
        self.proxies = get_proxies()
        self._token_storage = get_token_storage()
        self._token_key = f"{token_cache_namespace('feishu', app_id, app_secret)}:tenant_access_token"

    def _request(self, method: str, path: str, **kwargs) -> Dict[str, Any]:
        response = requests.request(
            method, f'{self.BASE_URL}{path}', proxies=self.proxies, timeout=10,
            allow_redirects=False, **kwargs,
        )
        if response.status_code != 200:
            raise RuntimeError("飞书 HTTP 请求失败")
        result = response.json()
        code = result.get('code') if isinstance(result, dict) else None
        if type(code) is not int or code != 0:
            raise RuntimeError('飞书 API 调用失败')
        return result

    def get_user_access_token(self, code: str, redirect_uri: str = '') -> Dict[str, Any]:
        data = {
            'grant_type': 'authorization_code',
            'client_id': self.app_id,
            'client_secret': self.app_secret,
            'code': code,
        }
        if redirect_uri:
            data['redirect_uri'] = redirect_uri
        return self._request('POST', '/authen/v2/oauth/token', json=data)

    def get_user_info(self, user_access_token: str) -> Dict[str, Any]:
        result = self._request(
            'GET', '/authen/v1/user_info',
            headers={'Authorization': f'Bearer {user_access_token}'},
        )
        return result['data']

    def get_user_info_by_code(self, code: str, redirect_uri: str = '') -> Dict[str, Any]:
        token = self.get_user_access_token(code, redirect_uri).get('access_token')
        if not isinstance(token, str) or not token:
            raise RuntimeError('飞书用户令牌获取失败')
        return self.get_user_info(token)

    def _get_tenant_access_token(self) -> str:
        token = self._token_storage.get(self._token_key)
        if token:
            return token
        result = self._request(
            'POST', '/auth/v3/tenant_access_token/internal',
            json={'app_id': self.app_id, 'app_secret': self.app_secret},
        )
        token = result.get('tenant_access_token')
        if not isinstance(token, str) or not token:
            raise RuntimeError('飞书应用令牌获取失败')
        self._token_storage.set(self._token_key, token, ttl=max(0, result.get('expire', 0) - 60))
        return token

    def get_employee(self, open_id: str) -> Dict[str, Any]:
        token = self._get_tenant_access_token()
        result = self._request(
            'GET', f'/contact/v3/users/{quote(open_id, safe="")}',
            headers={'Authorization': f'Bearer {token}'},
            params={'user_id_type': 'open_id'},
        )
        return result['data']['user']


def _active(member):
    status = member.get('status')
    return (
        isinstance(status, dict)
        and status.get('is_activated') is True
        and all(status.get(field) is False for field in ('is_frozen', 'is_resigned', 'is_exited', 'is_unjoin'))
    )


def _authorization(provider, home_url, redirect_uri, state, exchange):
    data = provider.get_auth_config(home_url, redirect_uri)
    return {**data, 'authorization_url': authorization_url(
        'https://accounts.feishu.cn/open-apis/authen/v1/authorize',
        client_id=data.get('app_id'), redirect_uri=redirect_uri, response_type='code', state=state,
    )}


class FeishuProvider(BaseOAuthProvider):
    login = OAuthLogin(
        label='飞书',
        required=(
            OAuthField('app_id', '应用 ID', 'FEISHU_APP_ID', application_id=True, kind='identifier'),
            OAuthField('app_secret', '应用 Secret', 'FEISHU_APP_SECRET'),
        ),
        active=_active,
        authorize=_authorization,
        identity_fields=('tenant_key',),
        require_callback_entry=False,
        validate_in_development=False,
    )
    config_extension = login.application_credentials(
        'app_secret', targets=('app_id',),
        fields=(ManagedField('tenant_key', '飞书租户标识', default='', max_length=128),),
    )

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
