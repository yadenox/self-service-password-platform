"""Synthetic upstream HTTP exchanges shared by offline and LDAP lab tests."""

import json
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlsplit

from requests import Response


USERNAME = "office-employee"
EMAIL = f"{USERNAME}@sspp.invalid"
SUBJECT = "office-provider-subject"
APP_TOKEN = "office-provider-app-token"
USER_TOKEN = "office-provider-user-token"
TICKET = "office-provider-user-ticket"

APPS = {
    "wework": {"corp_id": "lab-wework", "agent_id": "1", "agent_secret": "lab-wework-secret"},
    "ding": {"corp_id": "lab-ding", "app_id": "1", "app_key": "lab-ding-key", "app_secret": "lab-ding-secret"},
    "feishu": {"app_id": "lab-feishu", "app_secret": "lab-feishu-secret"},
}


@dataclass(frozen=True)
class Endpoint:
    payload: dict
    fields: dict = field(default_factory=dict)
    bearer: str = ""


def office_routes(provider, code, email, active, redirect_uri):
    app = APPS[provider]
    if provider == "wework":
        return "qyapi.weixin.qq.com", {
            ("GET", "/cgi-bin/gettoken"): Endpoint(
                {"errcode": 0, "access_token": APP_TOKEN},
                {"corpid": app["corp_id"], "corpsecret": app["agent_secret"]},
            ),
            ("GET", "/cgi-bin/auth/getuserinfo"): Endpoint(
                {"errcode": 0, "UserId": SUBJECT, "user_ticket": TICKET},
                {"code": code, "access_token": APP_TOKEN},
            ),
            ("GET", "/cgi-bin/user/get"): Endpoint(
                {"errcode": 0, "userid": SUBJECT, "status": 1 if active else 5},
                {"userid": SUBJECT, "access_token": APP_TOKEN},
            ),
            ("POST", "/cgi-bin/auth/getuserdetail"): Endpoint(
                {"errcode": 0, "userid": SUBJECT, "email": email},
                {"user_ticket": TICKET, "access_token": APP_TOKEN},
            ),
        }
    if provider == "ding":
        return "oapi.dingtalk.com", {
            ("GET", "/gettoken"): Endpoint(
                {"errcode": 0, "access_token": APP_TOKEN},
                {"appkey": app["app_key"], "appsecret": app["app_secret"]},
            ),
            ("POST", "/topapi/v2/user/getuserinfo"): Endpoint(
                {"errcode": 0, "result": {"userid": SUBJECT}},
                {"code": code, "access_token": APP_TOKEN},
            ),
            ("POST", "/topapi/v2/user/get"): Endpoint(
                {"errcode": 0, "result": {"userid": SUBJECT, "active": active, "email": email}},
                {"userid": SUBJECT, "access_token": APP_TOKEN},
            ),
        }

    return "open.feishu.cn", {
        ("POST", "/open-apis/authen/v2/oauth/token"): Endpoint(
            {"code": 0, "access_token": USER_TOKEN},
            {
                "code": code, "redirect_uri": redirect_uri, "client_id": app["app_id"],
                "client_secret": app["app_secret"], "grant_type": "authorization_code",
            },
        ),
        ("GET", "/open-apis/authen/v1/user_info"): Endpoint(
            {"code": 0, "data": {"open_id": SUBJECT, "email": email}},
            bearer=USER_TOKEN,
        ),
        ("POST", "/open-apis/auth/v3/tenant_access_token/internal"): Endpoint(
            {"code": 0, "tenant_access_token": APP_TOKEN, "expire": 7200},
            {"app_id": app["app_id"], "app_secret": app["app_secret"]},
        ),
        ("GET", f"/open-apis/contact/v3/users/{SUBJECT}"): Endpoint(
            {"code": 0, "data": {"user": {"open_id": SUBJECT, "status": {
                "is_activated": active, "is_resigned": not active, "is_frozen": False,
                "is_exited": False, "is_unjoin": False,
            }}}},
            {"user_id_type": "open_id"},
            bearer=APP_TOKEN,
        ),
    }


def office_http(provider, code, email, active, redirect_uri):
    host, routes = office_routes(provider, code, email, active, redirect_uri)

    def send(_session, request, **_kwargs):
        url = urlsplit(request.url)
        key = (request.method, url.path)
        assert url.scheme == "https" and url.netloc == host and key in routes, "Unexpected office HTTP endpoint"
        endpoint = routes[key]
        actual = dict(parse_qsl(url.query))
        if request.body:
            actual.update(json.loads(request.body))
        assert actual == endpoint.fields, f"Unexpected fields for {url.path}"
        if endpoint.bearer:
            assert request.headers.get("Authorization") == f"Bearer {endpoint.bearer}"

        response = Response()
        response.status_code = 200
        response.request = request
        response.url = request.url
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(endpoint.payload).encode()
        return response

    return send
