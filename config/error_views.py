"""Return generic application errors without rendering request context."""

from html import escape

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.cache import add_never_cache_headers, patch_vary_headers
from django.utils.translation import get_language, gettext, gettext_lazy

from utils.config import get_config
from utils.config.branding import normalize_text


_ERRORS = {
    400: ('bad_request', gettext_lazy('请求有误'), gettext_lazy('请返回后重试。')),
    403: ('forbidden', gettext_lazy('无法访问此页面'), gettext_lazy('当前请求无法访问此页面。')),
    404: ('not_found', gettext_lazy('页面不存在'), gettext_lazy('请检查页面地址，或返回入口。')),
    500: ('internal_error', gettext_lazy('服务暂时不可用'), gettext_lazy('请稍后重试。')),
}
_CSRF = ('csrf_failed', gettext_lazy('请求验证未通过'), gettext_lazy('请重新打开页面后再试。'))


def _json_media_type(media_type):
    media_type = media_type.lower()
    return media_type.startswith('application/') and (media_type == 'application/json' or media_type.endswith('+json'))


def _wants_json(request, path):
    if path == '/api' or path.startswith('/api/') or _json_media_type(request.content_type or ''):
        return True
    json_types = [media_type for accept in request.accepted_types
                  if _json_media_type(media_type := f'{accept.main_type}/{accept.sub_type}')]
    return bool(json_types and request.get_preferred_type(['text/html', *json_types]) in json_types)


def _safe_site_title():
    try:
        config = get_config()
        title = normalize_text(config.get('branding.name'))
        if title:
            return title
        title = normalize_text(config.get('app.title'))
        return '' if title in ('账号自助服务', '密码自助服务', 'Self-Service') else title
    except Exception:
        return ''


def _fallback_html(context):
    lang = escape(context['language_code'])
    title = escape(context['error_title'])
    message = escape(context['error_message'])
    url, label = escape(context['return_url']), escape(context['return_label'])
    return (f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
            f'<title>{title}</title></head><body><main><h1>{title}</h1><p>{message}</p>'
            f'<a href="{url}">{label}</a></main></body></html>')


def _html_error(status, title, message, *, is_console):
    context = {
        'error_code': status,
        'error_title': title,
        'error_message': message,
        'return_url': '/console/login/' if is_console else '/',
        'return_label': gettext('返回控制台登录') if is_console else gettext('返回首页'),
        'is_console': is_console,
        'language_code': get_language() or settings.LANGUAGE_CODE,
        'site_title': _safe_site_title() if status in (403, 404) else '',
    }
    try:
        context['return_url'] = reverse('console_login' if is_console else 'index')
        content = render_to_string('error.html', context)
    except Exception:
        content = _fallback_html(context)
    return HttpResponse(content, status=status)


def _response(request, status, *, csrf=False):
    path = request.path_info
    is_console = path == '/console' or path.startswith('/console/')
    code, title, message = _CSRF if csrf else _ERRORS[status]
    if _wants_json(request, path):
        if is_console:
            data = {'code': 'reauth_required' if csrf else code, 'error': str(message)}
        else:
            data = {'success': False, 'error_code': code.upper(), 'message': str(message), 'data': {}}
        response = JsonResponse(data, status=status)
    else:
        response = _html_error(status, str(title), str(message), is_console=is_console)
    add_never_cache_headers(response)
    patch_vary_headers(response, ('Accept',))
    return response


def bad_request(request, exception):
    return _response(request, 400)


def permission_denied(request, exception):
    return _response(request, 403)


def page_not_found(request, exception):
    return _response(request, 404)


def server_error(request):
    return _response(request, 500)


def csrf_failure(request, reason=''):
    return _response(request, 403, csrf=True)
