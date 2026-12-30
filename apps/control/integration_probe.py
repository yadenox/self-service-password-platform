"""Check the configured credentials at a platform's application-token endpoint."""

import json
import os
from contextlib import closing
from enum import Enum
from time import monotonic

import requests
from django.views.decorators.debug import sensitive_variables
from requests.adapters import HTTPAdapter

from utils.config.config_manager import ConfigManager
from utils.proxy_manager import ProxyManager


_ENDPOINTS = {
    'wework': (
        'GET', 'https://qyapi.weixin.qq.com/cgi-bin/gettoken',
        {'corpid': 'corp_id', 'corpsecret': 'agent_secret'}, 'errcode', 'access_token',
    ),
    'ding': (
        'GET', 'https://oapi.dingtalk.com/gettoken',
        {'appkey': 'app_key', 'appsecret': 'app_secret'}, 'errcode', 'access_token',
    ),
    'feishu': (
        'POST', 'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
        {'app_id': 'app_id', 'app_secret': 'app_secret'}, 'code', 'tenant_access_token',
    ),
}
_REQUEST_TIMEOUT = (2, 4)
_MAX_RESPONSE_BYTES = 16 * 1024


class TokenProbeResult(Enum):
    SUCCESS = 'success'
    FAILED = 'failed'
    FEISHU_POLICY_DENIED = 'feishu_policy_denied'


def _https_proxies(config):
    proxy = config.get_dict('network.proxy')
    url = proxy.get('https_proxy', '')
    if not proxy.get('enabled') or not isinstance(url, str) or not url.strip():
        return {}
    url = url.strip()
    username = proxy.get('proxy_username') or ''
    password = proxy.get('proxy_password') or ''
    if isinstance(username, str) and isinstance(password, str) and username.strip() and password.strip():
        url = ProxyManager._add_auth_to_proxy(url, username.strip(), password.strip())
    return {'https': url}


@sensitive_variables()
def check_application_token(config: ConfigManager, provider: str) -> bool:
    """Return whether the current realm's app credentials obtain a token."""
    return probe_application_token(config, provider) is TokenProbeResult.SUCCESS


@sensitive_variables()
def probe_application_token(config: ConfigManager, provider: str) -> TokenProbeResult:
    """Check the token endpoint and classify allowlisted diagnostics."""
    if not isinstance(config, ConfigManager) or not isinstance(provider, str) or provider not in _ENDPOINTS:
        return TokenProbeResult.FAILED
    method, endpoint, fields, code_field, token_field = _ENDPOINTS[provider]
    try:
        settings = config.get_dict(f'oauth_providers.{provider}')
        credentials = {parameter: settings.get(key) for parameter, key in fields.items()}
        if not all(isinstance(value, str) and value.strip() for value in credentials.values()):
            return TokenProbeResult.FAILED

        request = requests.Request(
            method, endpoint,
            headers={'Accept': 'application/json', 'Accept-Encoding': 'identity'},
            **{'params' if method == 'GET' else 'json': credentials},
        ).prepare()
        verify = os.environ.get('REQUESTS_CA_BUNDLE') or os.environ.get('CURL_CA_BUNDLE') or True
        proxies = _https_proxies(config)
        deadline = monotonic() + sum(_REQUEST_TIMEOUT)
        # The adapter sends once without processing Location or importing ambient proxy and auth settings.
        with closing(HTTPAdapter(max_retries=0)) as adapter:
            with adapter.send(request, timeout=_REQUEST_TIMEOUT, stream=True, verify=verify, proxies=proxies) as response:
                if response.status_code != 200:
                    return TokenProbeResult.FAILED
                body = bytearray()
                for chunk in response.iter_content(chunk_size=1024):
                    if monotonic() > deadline or len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                        return TokenProbeResult.FAILED
                    body.extend(chunk)
                if monotonic() > deadline:
                    return TokenProbeResult.FAILED
                payload = json.loads(body)
    except (requests.RequestException, OSError, ValueError, RecursionError):
        return TokenProbeResult.FAILED

    if not isinstance(payload, dict):
        return TokenProbeResult.FAILED
    code = payload.get(code_field)
    if type(code) is not int:
        return TokenProbeResult.FAILED
    if provider == 'feishu' and code == 21001:
        return TokenProbeResult.FEISHU_POLICY_DENIED
    token = payload.get(token_field)
    if code == 0 and isinstance(token, str) and token.strip():
        return TokenProbeResult.SUCCESS
    return TokenProbeResult.FAILED
