from django.conf import settings
from django.core.exceptions import DisallowedHost
from django.utils.translation import override

from .views import failure


def setup_response(get_response):
    def wrapped(request):
        try:
            request.get_host()
        except DisallowedHost:
            with override(settings.LANGUAGE_CODE):
                response = failure(request, status=400)
        else:
            response = get_response(request)
        response['Cache-Control'] = 'no-store, no-cache, max-age=0, must-revalidate, private'
        response['Pragma'] = 'no-cache'
        response['Referrer-Policy'] = 'same-origin'
        response['X-Frame-Options'] = 'DENY'
        response['X-Content-Type-Options'] = 'nosniff'
        style_digest = getattr(response, 'setup_style_digest', '')
        styles = f"'self' 'sha256-{style_digest}'" if style_digest else "'self'"
        response['Content-Security-Policy'] = (
            f"default-src 'none'; script-src 'self'; style-src {styles}; connect-src 'self'; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        return response

    return wrapped
