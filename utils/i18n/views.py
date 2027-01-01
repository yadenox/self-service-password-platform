from django.conf import settings
from django.core import signing
from django.http import HttpResponseBadRequest, HttpResponseRedirect
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST

from .navigation import DESTINATION_SALT, configuration_group_destination, is_local_destination


@require_POST
@csrf_protect
@never_cache
def set_language(request):
    languages = request.POST.getlist('language')
    targets = request.POST.getlist('next')
    groups = request.POST.getlist('group')
    if len(languages) != 1 or languages[0] not in dict(settings.LANGUAGES) or len(targets) != 1:
        return HttpResponseBadRequest(_('请选择有效的语言并重试。'))

    try:
        destination = signing.loads(targets[0], salt=DESTINATION_SALT)
    except signing.BadSignature:
        return HttpResponseBadRequest(_('无法返回当前页，请刷新后重试。'))
    if not is_local_destination(destination) or len(groups) > 1:
        return HttpResponseBadRequest(_('无法返回当前页，请刷新后重试。'))
    if groups and groups[0]:
        destination = configuration_group_destination(destination, groups[0])
        if destination is None:
            return HttpResponseBadRequest(_('无法返回当前页，请刷新后重试。'))

    response = HttpResponseRedirect(destination, status=303)
    response.set_cookie(
        settings.LANGUAGE_COOKIE_NAME,
        languages[0],
        max_age=settings.LANGUAGE_COOKIE_AGE,
        path=settings.LANGUAGE_COOKIE_PATH,
        secure=request.is_secure() or settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite='Lax',
    )
    return response
