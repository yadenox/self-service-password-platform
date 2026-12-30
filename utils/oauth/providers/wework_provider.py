# -*- coding: utf-8 -*-
from typing import Tuple, Optional, Dict, Any
from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.config.managed import ManagedField
from utils.format_username import format2username
from utils.config.wework import (
    WEWORK_MAPPING, WEWORK_TRUST_FIELD, deployment_trusts_wework_userid,
    WEWORK_PRIVATE_SCOPE, WEWORK_SILENT_SCOPE, validate_wework_configuration, wework_scope, wework_silent_username,
)
from utils.oauth.base_provider import BaseOAuthProvider, token_cache_namespace
from utils.oauth.login import OAuthField, OAuthLogin, authorization_url
from utils.storage.memorystorage import get_token_storage
from utils.storage.cache import WeWorkCache
from utils.wework_api.abstract_api import ApiException, AbstractApi
from utils.logger_factory import get_logger

logger = get_logger(__name__)


def _authorization(provider, home_url, redirect_uri, state, exchange):
    data = provider.get_auth_config(home_url, redirect_uri)
    scope = exchange['wework_scope']
    return {**data, 'scope': scope, 'authorization_url': authorization_url(
        'https://open.weixin.qq.com/connect/oauth2/authorize',
        appid=data.get('app_id'), agentid=data.get('agent_id'), redirect_uri=redirect_uri,
        response_type='code', scope=scope, state=state,
    ) + '#wechat_redirect'}


def _directory_identifier(oauth_id, member, exchange):
    if exchange.get('wework_scope') == WEWORK_SILENT_SCOPE:
        username = wework_silent_username(get_config(), oauth_id, member)
        return bool(username), username
    return None


def _map_username(identifier, exchange):
    if exchange.get('wework_scope', WEWORK_PRIVATE_SCOPE) == WEWORK_SILENT_SCOPE:
        return True, identifier
    return format2username(identifier)


def _validate_mapping(baseline, config, prefix):
    keys = [config.get(f'{WEWORK_MAPPING}.primary', 'email'), *config.get(f'{WEWORK_MAPPING}.fallback', [])]
    if any(key not in ('email', 'biz_mail', 'userid') for key in keys):
        raise ConfigurationError(prefix + WEWORK_MAPPING, '请选择 email、biz_mail 或 userid。')
    if 'userid' in keys and not (config.get(WEWORK_TRUST_FIELD, False) or deployment_trusts_wework_userid(baseline)):
        raise ConfigurationError(prefix + WEWORK_TRUST_FIELD, '请先确认企业微信 UserID 与目录登录名一一对应。')


class WeWorkProvider(BaseOAuthProvider, AbstractApi):
    """企业微信OAuth提供商"""

    login = OAuthLogin(
        label='企业微信',
        required=(
            OAuthField('corp_id', '企业 ID', 'WEWORK_CORP_ID', application_id=True),
            OAuthField('agent_id', '应用 AgentId', 'WEWORK_AGENT_ID', application_id=True, kind='identifier'),
            OAuthField('agent_secret', '应用 Secret', 'WEWORK_AGENT_SECRET'),
        ),
        active=lambda member: type(member.get('status')) is int and member['status'] == 1,
        authorize=_authorization,
        prepare=lambda provider: {'wework_scope': wework_scope(get_config())},
        accepts_exchange=lambda exchange: (
            exchange.get('wework_scope', WEWORK_PRIVATE_SCOPE) == wework_scope(get_config())
        ),
        identifier=_directory_identifier,
        map_username=_map_username,
        validate=validate_wework_configuration,
        validate_managed=_validate_mapping,
        require_callback_entry=False,
        validate_in_development=False,
    )
    config_extension = login.application_credentials(
        'agent_secret', targets=('corp_id', 'agent_id'),
        fields=(
            ManagedField('scope', '网页授权模式', 'choice', default=WEWORK_PRIVATE_SCOPE,
                         choices=((WEWORK_PRIVATE_SCOPE, '私密授权'), (WEWORK_SILENT_SCOPE, '静默授权')),
                         help_text='静默授权须使用 userid，备用字段须为空。'),
            ManagedField('trust_userid_mapping', '确认 UserID 与目录登录名一一对应', 'boolean', default=False),
        ),
    )
    
    # API类型定义
    CORP_API_TYPE = {
        'GET_USER_TICKET_OAUTH2': ['/cgi-bin/auth/getuserinfo?access_token=ACCESS_TOKEN', 'GET'],
        'GET_USER_INFO_OAUTH2': ['/cgi-bin/auth/getuserdetail?access_token=ACCESS_TOKEN', 'POST'],
        'GET_ACCESS_TOKEN': ['/cgi-bin/gettoken', 'GET'],
        'USER_CREATE': ['/cgi-bin/user/create?access_token=ACCESS_TOKEN', 'POST'],
        'USER_GET': ['/cgi-bin/user/get?access_token=ACCESS_TOKEN', 'GET'],
        'USER_UPDATE': ['/cgi-bin/user/update?access_token=ACCESS_TOKEN', 'POST'],
        'USER_DELETE': ['/cgi-bin/user/delete?access_token=ACCESS_TOKEN', 'GET'],
        'USER_BATCH_DELETE': ['/cgi-bin/user/batchdelete?access_token=ACCESS_TOKEN', 'POST'],
        'USER_SIMPLE_LIST': ['/cgi-bin/user/simplelist?access_token=ACCESS_TOKEN', 'GET'],
        'USER_LIST': ['/cgi-bin/user/list?access_token=ACCESS_TOKEN', 'GET'],
        'USERID_TO_OPENID': ['/cgi-bin/user/convert_to_openid?access_token=ACCESS_TOKEN', 'POST'],
        'OPENID_TO_USERID': ['/cgi-bin/user/convert_to_userid?access_token=ACCESS_TOKEN', 'POST'],
        'USER_AUTH_SUCCESS': ['/cgi-bin/user/authsucc?access_token=ACCESS_TOKEN', 'GET'],
        'DEPARTMENT_CREATE': ['/cgi-bin/department/create?access_token=ACCESS_TOKEN', 'POST'],
        'DEPARTMENT_UPDATE': ['/cgi-bin/department/update?access_token=ACCESS_TOKEN', 'POST'],
        'DEPARTMENT_DELETE': ['/cgi-bin/department/delete?access_token=ACCESS_TOKEN', 'GET'],
        'DEPARTMENT_LIST': ['/cgi-bin/department/list?access_token=ACCESS_TOKEN', 'GET'],
        'TAG_CREATE': ['/cgi-bin/tag/create?access_token=ACCESS_TOKEN', 'POST'],
        'TAG_UPDATE': ['/cgi-bin/tag/update?access_token=ACCESS_TOKEN', 'POST'],
        'TAG_DELETE': ['/cgi-bin/tag/delete?access_token=ACCESS_TOKEN', 'GET'],
        'TAG_GET_USER': ['/cgi-bin/tag/get?access_token=ACCESS_TOKEN', 'GET'],
        'TAG_ADD_USER': ['/cgi-bin/tag/addtagusers?access_token=ACCESS_TOKEN', 'POST'],
        'TAG_DELETE_USER': ['/cgi-bin/tag/deltagusers?access_token=ACCESS_TOKEN', 'POST'],
        'TAG_GET_LIST': ['/cgi-bin/tag/list?access_token=ACCESS_TOKEN', 'GET'],
        'BATCH_JOB_GET_RESULT': ['/cgi-bin/batch/getresult?access_token=ACCESS_TOKEN', 'GET'],
        'BATCH_INVITE': ['/cgi-bin/batch/invite?access_token=ACCESS_TOKEN', 'POST'],
        'AGENT_GET': ['/cgi-bin/agent/get?access_token=ACCESS_TOKEN', 'GET'],
        'AGENT_SET': ['/cgi-bin/agent/set?access_token=ACCESS_TOKEN', 'POST'],
        'AGENT_GET_LIST': ['/cgi-bin/agent/list?access_token=ACCESS_TOKEN', 'GET'],
        'MENU_CREATE': ['/cgi-bin/menu/create?access_token=ACCESS_TOKEN', 'POST'],
        'MENU_GET': ['/cgi-bin/menu/get?access_token=ACCESS_TOKEN', 'GET'],
        'MENU_DELETE': ['/cgi-bin/menu/delete?access_token=ACCESS_TOKEN', 'GET'],
        'MESSAGE_SEND': ['/cgi-bin/message/send?access_token=ACCESS_TOKEN', 'POST'],
        'MESSAGE_REVOKE': ['/cgi-bin/message/revoke?access_token=ACCESS_TOKEN', 'POST'],
        'MEDIA_GET': ['/cgi-bin/media/get?access_token=ACCESS_TOKEN', 'GET'],
        'GET_USER_INFO_BY_CODE': ['/cgi-bin/user/getuserinfo?access_token=ACCESS_TOKEN', 'GET'],
        'GET_USER_DETAIL': ['/cgi-bin/user/getuserdetail?access_token=ACCESS_TOKEN', 'POST'],
        'GET_TICKET': ['/cgi-bin/ticket/get?access_token=ACCESS_TOKEN', 'GET'],
        'GET_JSAPI_TICKET': ['/cgi-bin/get_jsapi_ticket?access_token=ACCESS_TOKEN', 'GET'],
        'GET_CHECKIN_OPTION': ['/cgi-bin/checkin/getcheckinoption?access_token=ACCESS_TOKEN', 'POST'],
        'GET_CHECKIN_DATA': ['/cgi-bin/checkin/getcheckindata?access_token=ACCESS_TOKEN', 'POST'],
        'GET_APPROVAL_DATA': ['/cgi-bin/corp/getapprovaldata?access_token=ACCESS_TOKEN', 'POST'],
        'GET_INVOICE_INFO': ['/cgi-bin/card/invoice/reimburse/getinvoiceinfo?access_token=ACCESS_TOKEN', 'POST'],
        'UPDATE_INVOICE_STATUS':
            ['/cgi-bin/card/invoice/reimburse/updateinvoicestatus?access_token=ACCESS_TOKEN', 'POST'],
        'BATCH_UPDATE_INVOICE_STATUS':
            ['/cgi-bin/card/invoice/reimburse/updatestatusbatch?access_token=ACCESS_TOKEN', 'POST'],
        'BATCH_GET_INVOICE_INFO':
            ['/cgi-bin/card/invoice/reimburse/getinvoiceinfobatch?access_token=ACCESS_TOKEN', 'POST'],

        'APP_CHAT_CREATE': ['/cgi-bin/appchat/create?access_token=ACCESS_TOKEN', 'POST'],
        'APP_CHAT_GET': ['/cgi-bin/appchat/get?access_token=ACCESS_TOKEN', 'GET'],
        'APP_CHAT_UPDATE': ['/cgi-bin/appchat/update?access_token=ACCESS_TOKEN', 'POST'],
        'APP_CHAT_SEND': ['/cgi-bin/appchat/send?access_token=ACCESS_TOKEN', 'POST'],

        'MINIPROGRAM_CODE_TO_SESSION_KEY': ['/cgi-bin/miniprogram/jscode2session?access_token=ACCESS_TOKEN', 'GET'],
    }

    def __init__(self):
        """初始化企业微信提供商"""
        BaseOAuthProvider.__init__(self)
        AbstractApi.__init__(self)
        
        config = get_config()
        wework_config = config.get_dict('oauth_providers.wework')
        
        self._corp_id = wework_config.get('corp_id')
        self._agent_id = wework_config.get('agent_id')
        self._agent_secret = wework_config.get('agent_secret')
        self._scope = validate_wework_configuration(config)
        
        # 使用全局token存储单例，确保多个实例共享token
        self._storage = get_token_storage()
        namespace = token_cache_namespace('wework', self._corp_id, self._agent_id, self._agent_secret)
        self.cache = WeWorkCache(self._storage, namespace)
    
    @property
    def provider_name(self) -> str:
        """提供商名称"""
        return "企业微信"
    
    @property
    def provider_type(self) -> str:
        """提供商类型"""
        return "wework"
    
    @property
    def corp_id(self) -> str:
        """企业ID"""
        return self._corp_id
    
    @property
    def app_id(self) -> str:
        """应用ID"""
        return self._corp_id
    
    @property
    def agent_id(self) -> str:
        """应用代理ID"""
        return self._agent_id
    
    def access_token(self, *, force_refresh=False):
        """获取access_token，优先从缓存获取"""
        if force_refresh:
            self.cache.access_token.delete()
        access_token = self.cache.access_token.get()
        if access_token is None:
            ret = self.get_access_token()
            access_token = ret.get('access_token')
            if not isinstance(access_token, str) or not access_token:
                raise RuntimeError("企业微信应用令牌获取失败")
            expires_in = ret.get('expires_in', 7200)
            self.cache.access_token.set(value=access_token, ttl=expires_in)
        return access_token
    
    def get_access_token(self):
        """获取access_token"""
        return self.http_call(
            self.CORP_API_TYPE['GET_ACCESS_TOKEN'],
            {
                'corpid': self._corp_id,
                'corpsecret': self._agent_secret,
            })
    
    @staticmethod
    def _user_id(user_info: Dict[str, Any]) -> Optional[str]:
        ids = [user_info[field] for field in ('userid', 'UserId', 'user_id') if user_info.get(field) not in (None, '')]
        if not ids or not all(isinstance(value, str) and value == ids[0] for value in ids):
            return None
        return ids[0]

    def get_user_id_by_code(self, code: str) -> Tuple[bool, Optional[str]]:
        try:
            ticket = self.http_call(self.CORP_API_TYPE['GET_USER_TICKET_OAUTH2'], {'code': code})
            user_id = self._user_id(ticket)
            return bool(user_id), user_id
        except Exception:
            logger.warning("[企业微信] 授权码验证失败")
            return False, None

    def get_user_detail_by_user_id(self, user_id: str) -> Tuple[bool, Optional[Dict[str, Any]]]:
        try:
            member = self.http_call(self.CORP_API_TYPE['USER_GET'], {'userid': user_id})
            if self._user_id(member) == user_id:
                return True, member
        except Exception:
            logger.warning("[企业微信] 通讯录成员状态读取失败")
        return False, None

    def get_user_detail(self, code: str, redirect_uri: str) -> Tuple[bool, Any, Optional[Dict[str, Any]]]:
        try:
            ticket = self.http_call(self.CORP_API_TYPE['GET_USER_TICKET_OAUTH2'], {'code': code})
            user_id = self._user_id(ticket)
            if self._scope == WEWORK_SILENT_SCOPE:
                if not user_id or any(ticket.get(field) for field in ('OpenId', 'openid', 'open_id', 'external_userid')):
                    return False, None, None
                success, member = self.get_user_detail_by_user_id(user_id)
                if not success:
                    return False, None, None
                user_info = {'userid': user_id, 'status': member.get('status')}
                if wework_silent_username(get_config(), user_id, user_info) is None:
                    return False, None, None
                return True, user_id, user_info

            user_ticket = ticket.get('user_ticket') or ticket.get('UserTicket')
            if not user_id or not user_ticket:
                return False, None, None

            success, member = self.get_user_detail_by_user_id(user_id)
            if not success:
                return False, None, None

            detail = self.http_call(
                self.CORP_API_TYPE['GET_USER_INFO_OAUTH2'], {'user_ticket': user_ticket},
            )
            if self._user_id(detail) != user_id:
                return False, None, None

            user_info = {**detail, **member, 'userid': user_id, 'status': member.get('status')}
            # 新版通讯录接口可能省略手机号和邮箱，通过员工授权获取这些字段。
            for field in ('email', 'biz_mail', 'mobile'):
                user_info[field] = member.get(field) or detail.get(field)
            return True, user_id, user_info
        except ApiException as error:
            if error.errCode == 40014:
                self.cache.access_token.delete()
            logger.warning("[企业微信] OAuth 接口调用失败")
        except Exception:
            logger.warning("[企业微信] OAuth 验证失败")
        return False, None, None
