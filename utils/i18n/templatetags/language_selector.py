from django import template
from django.utils.html import json_script
from django.utils.translation import get_language

from ..locale_plugins import installed_locale_packs
from ..navigation import page_destination


register = template.Library()


@register.simple_tag
def browser_language_pack():
    language = get_language()
    for pack in installed_locale_packs():
        if pack.plugin.id == language:
            return json_script({
                'language': language, 'frontend': pack.frontend, 'javascript': pack.javascript,
            }, 'sspp-language-pack')
    return ''


@register.simple_tag(takes_context=True)
def language_switch_destination(context):
    request = context.get('request')
    # Reloading an OAuth launch would replace the pending authorization.
    if request is None or context.get('oauth_config'):
        return ''
    return page_destination(request)
