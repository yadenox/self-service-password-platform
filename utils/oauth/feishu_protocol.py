"""Directory and token requests shared by Feishu and Lark sign-in."""

from typing import Any, Dict
from urllib.parse import quote

import requests

from utils.oauth.base_provider import token_cache_namespace
from utils.proxy_manager import get_proxies
from utils.storage.memorystorage import get_token_storage


class FeishuAPIClient:
    BASE_URL = 'https://open.feishu.cn/open-apis'
    TOKEN_NAMESPACE = 'feishu'

    def __init__(self, app_id: str, app_secret: str, *, token_storage=None):
        self.app_id = app_id
        self.app_secret = app_secret
        self.proxies = get_proxies()
        self._token_storage = get_token_storage() if token_storage is None else token_storage
        self._token_key = f"{token_cache_namespace(self.TOKEN_NAMESPACE, app_id, app_secret)}:tenant_access_token"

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
