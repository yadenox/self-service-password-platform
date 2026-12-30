# -*- coding: utf-8 -*-
"""
钉钉OAuth提供商实现 - 使用新版 API
基于钉钉开放平台 v2 接口（https://open.dingtalk.com）
"""
from typing import Tuple, Optional, Dict, Any
import requests
from utils.config import get_config
from utils.oauth.base_provider import BaseOAuthProvider, token_cache_namespace
from utils.oauth.login import OAuthField, OAuthLogin
from utils.proxy_manager import get_proxies
from utils.logger_factory import get_logger
from utils.storage.cache import DingDingCache
from utils.storage.memorystorage import get_token_storage

logger = get_logger(__name__)


class DingTalkAPIClient:
    """
    钉钉新版 API 客户端
    
    使用钉钉开放平台 v2 接口，支持：
    1. 自动 access_token 管理和刷新
    2. HTTP 代理支持
    """
    
    # API 基础地址
    BASE_URL = "https://oapi.dingtalk.com"
    
    def __init__(self, app_key: str, app_secret: str):
        """
        初始化钉钉 API 客户端
        
        Args:
            app_key: 应用的 AppKey
            app_secret: 应用的 AppSecret
        """
        self.app_key = app_key
        self.app_secret = app_secret
        self.proxies = get_proxies()
        
        self.cache = DingDingCache(get_token_storage(), token_cache_namespace('ding', app_key, app_secret))
        
        if self.proxies:
            logger.info("[钉钉API] 已启用HTTP代理")
    
    def _request(self, method: str, url: str, **kwargs) -> Dict[str, Any]:
        """
        发起 HTTP 请求
        
        Args:
            method: HTTP 方法（GET/POST）
            url: 请求 URL
            **kwargs: 其他请求参数
            
        Returns:
            响应 JSON 数据
            
        Raises:
            Exception: 请求失败时抛出
        """
        if self.proxies:
            kwargs['proxies'] = self.proxies
        
        # 设置超时
        kwargs.setdefault('timeout', 10)
        
        response = requests.request(method, url, allow_redirects=False, **kwargs)
        if response.status_code != 200:
            raise RuntimeError("钉钉 HTTP 请求失败")
        result = response.json()
        code = result.get('errcode') if isinstance(result, dict) else None
        if type(code) is not int or code != 0:
            raise RuntimeError("钉钉 API 调用失败")
        return result

    def get_access_token(self, force_refresh: bool = False) -> str:
        """
        获取 access_token（自动缓存和刷新）
        
        Args:
            force_refresh: 是否强制刷新 token
            
        Returns:
            access_token 字符串
            
        Raises:
            Exception: 获取 token 失败时抛出
        """
        if not force_refresh:
            token = self.cache.access_token.get()
            if token:
                return token
        
        # 获取新的 access_token
        url = f"{self.BASE_URL}/gettoken"
        params = {
            'appkey': self.app_key,
            'appsecret': self.app_secret
        }
        
        result = self._request('GET', url, params=params)
        token = result.get('access_token')
        if not isinstance(token, str) or not token:
            raise RuntimeError('钉钉应用令牌获取失败')

        self.cache.access_token.set(value=token, ttl=max(0, result.get('expires_in', 7200) - 300))
        return token

    def get_user_info_by_code(self, code: str) -> Dict[str, Any]:
        """
        通过免登授权码获取用户信息（新版 API）
        
        API: POST /topapi/v2/user/getuserinfo
        文档: https://open.dingtalk.com/document/orgapp/obtain-the-userid-of-a-user-by-using-the-log-free
        
        Args:
            code: 免登授权码（临时授权码）
            
        Returns:
            用户信息字典，包含 userid 等字段
            
        Raises:
            Exception: 请求失败时抛出
        """
        access_token = self.get_access_token()
        url = f"{self.BASE_URL}/topapi/v2/user/getuserinfo"
        
        params = {'access_token': access_token}
        data = {'code': code}
        
        result = self._request('POST', url, params=params, json=data)
        return result['result']

    def get_user_detail(self, user_id: str) -> Dict[str, Any]:
        """
        获取用户详细信息（新版 API）
        
        API: POST /topapi/v2/user/get
        文档: https://open.dingtalk.com/document/orgapp/query-user-details
        
        Args:
            user_id: 用户 userid
            
        Returns:
            用户详细信息字典
            
        Raises:
            Exception: 请求失败时抛出
        """
        access_token = self.get_access_token()
        url = f"{self.BASE_URL}/topapi/v2/user/get"
        
        params = {'access_token': access_token}
        data = {'userid': user_id}
        
        result = self._request('POST', url, params=params, json=data)
        return result['result']


def _authorization(provider, home_url, redirect_uri, state, exchange):
    return {**provider.get_auth_config(home_url, redirect_uri), 'frontend': 'ding_sdk'}


class DingTalkProvider(BaseOAuthProvider):
    """钉钉OAuth提供商 - 新版 API 实现"""

    login = OAuthLogin(
        label='钉钉',
        required=(
            OAuthField('corp_id', '企业 ID', 'DING_CORP_ID', application_id=True),
            OAuthField('app_id', '应用 AgentId', 'DING_AGENT_ID', application_id=True, kind='identifier'),
            OAuthField('app_key', '应用 AppKey', 'DING_APP_KEY', application_id=True),
            OAuthField('app_secret', '应用 AppSecret', 'DING_APP_SECRET'),
        ),
        active=lambda member: member.get('active') is True and member.get('disable_status', False) is False,
        authorize=_authorization,
        require_callback_entry=False,
        validate_in_development=False,
    )
    config_extension = login.application_credentials('app_secret', targets=('corp_id', 'app_key', 'app_id'))
    
    def __init__(self):
        """初始化钉钉提供商"""
        super().__init__()
        config = get_config()
        ding_config = config.get_dict('oauth_providers.ding')
        
        self._corp_id = ding_config.get('corp_id')
        self._app_key = ding_config.get('app_key')
        self._app_secret = ding_config.get('app_secret')
        self._app_id = ding_config.get('app_id')
        
        # 初始化新版 API 客户端
        self._client = DingTalkAPIClient(self._app_key, self._app_secret)
        
        logger.debug("[钉钉Provider] 初始化完成")
    
    @property
    def provider_name(self) -> str:
        """提供商名称"""
        return "钉钉"
    
    @property
    def provider_type(self) -> str:
        """提供商类型"""
        return "ding"
    
    @property
    def corp_id(self) -> str:
        """企业ID"""
        return self._corp_id
    
    @property
    def app_id(self) -> str:
        """应用ID"""
        return self._app_id
    
    def get_user_id_by_code(self, code: str) -> Tuple[bool, Optional[str]]:
        try:
            user_id = self._client.get_user_info_by_code(code).get('userid')
            if isinstance(user_id, str) and user_id:
                return True, user_id
        except Exception:
            logger.warning("[钉钉] 免登验证失败")
        return False, None

    def get_user_detail_by_user_id(self, user_id: str) -> Tuple[bool, Optional[Dict[str, Any]]]:
        try:
            detail = self._client.get_user_detail(user_id)
            if detail.get('userid') == user_id:
                return True, detail
        except Exception:
            logger.warning("[钉钉] 用户详情读取失败")
        return False, None

    def get_user_detail(self, code: str, redirect_uri: str) -> Tuple[bool, Any, Optional[Dict[str, Any]]]:
        success, user_id = self.get_user_id_by_code(code)
        if not success:
            return False, None, None
        success, detail = self.get_user_detail_by_user_id(user_id)
        if not success:
            return False, None, None
        return True, user_id, detail
