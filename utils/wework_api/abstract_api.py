# -*- coding: utf-8 -*-
#!/usr/bin/env python
# -*- coding:utf-8 -*-

from urllib.parse import quote

import requests
from utils.proxy_manager import get_proxies


class ApiException(Exception):
    def __init__(self, errCode, errMsg):
        self.errCode = errCode
        self.errMsg = errMsg


class AbstractApi(object):
    def __init__(self):
        return

    def access_token(self, *, force_refresh=False):
        raise NotImplementedError

    def http_call(self, url_type, args=None):
        path, method = url_type
        if method not in ('GET', 'POST'):
            raise ApiException(-1, "unknown method type")
        url = f"https://qyapi.weixin.qq.com/{path.lstrip('/')}"
        fields = {'params': args} if method == 'GET' else {'json': args}
        if 'ACCESS_TOKEN' not in url:
            return self.__check_response(self.__request(method, url, **fields))

        token = self.access_token()
        response = self.__request(method, url.replace('ACCESS_TOKEN', quote(token, safe='')), **fields)
        if self.__token_expired(response.get('errcode')):
            token = self.access_token(force_refresh=True)
            response = self.__request(method, url.replace('ACCESS_TOKEN', quote(token, safe='')), **fields)
        return self.__check_response(response)

    @staticmethod
    def __request(method, url, **kwargs):
        response = requests.request(
            method, url, proxies=get_proxies(), timeout=10, allow_redirects=False, **kwargs,
        )
        if response.status_code != 200:
            raise RuntimeError("企业微信 HTTP 请求失败")
        payload = response.json()
        if not isinstance(payload, dict):
            raise RuntimeError("企业微信 API 响应格式无效")
        return payload

    @staticmethod
    def __check_response(response):
        err_code = response.get('errcode')
        if type(err_code) is int and err_code == 0:
            return response
        raise ApiException(err_code, response.get('errmsg'))

    @staticmethod
    def __token_expired(err_code):
        return type(err_code) is int and err_code in (40014, 42001, 42007, 42009)
