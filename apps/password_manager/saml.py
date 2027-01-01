"""Browser-bound, SP-initiated employee SAML sign-in."""

import re
import secrets
from hashlib import sha256
from math import ceil
from time import time

from django.core.cache import cache
from django.http import Http404, HttpResponse
from django.shortcuts import redirect
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_POST

from utils.config.realms import REALM_SESSION_KEY, current_realm, enabled_providers, realm_names, use_realm
from utils.ldap import LDAPFactory
from utils.oauth import OAuthFactory
from utils.oauth.saml_contract import MAX_RESPONSE_BYTES, PROVIDER, RESPONSE_MAX_AGE
from utils.rate_limiter import cache_supports_atomic_operations

from .oauth_entry import saml_acs_url
from .response_handler import SessionManager
from .views import OAUTH_DESTINATIONS, _get_home_url, _oauth_failure, _oauth_redirect, audit_logger


_BROWSER_COOKIE = '__Host-sspp_saml'
_SESSION_MARKER = 'auth_saml_flow'
_TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
_REPLAY_TIMEOUT = RESPONSE_MAX_AGE + 120


def _cache_key(kind, *values):
    digest = sha256('\0'.join(values).encode()).hexdigest()
    return f'sspp:saml:{kind}:{digest}'


def _same_origin(request, origin):
    return origin.startswith('https://') and request.build_absolute_uri(request.path) == origin + request.path


def _available(realm):
    return (PROVIDER in enabled_providers() and OAuthFactory.login_for(PROVIDER) is not None
            and realm == current_realm() and cache_supports_atomic_operations())


@sensitive_variables()
def start_saml(request, destination, *, continuation=None):
    realm = current_realm()
    origin = _get_home_url(request)
    if not _available(realm) or not _same_origin(request, origin) or destination not in OAUTH_DESTINATIONS:
        return _oauth_failure('INVALID_STATE', PROVIDER)
    provider = OAuthFactory.create_provider(PROVIDER)
    acs = saml_acs_url(origin, realm)
    relay = secrets.token_urlsafe(32)
    browser_proof = secrets.token_urlsafe(32)
    location, request_id = provider.begin(acs, relay, force_authn=bool(continuation))
    if not request_id:
        return _oauth_failure('INVALID_STATE', PROVIDER)

    SessionManager.clear_session(request)
    request.session.cycle_key()
    request.session[REALM_SESSION_KEY] = realm
    marker = _cache_key('browser', browser_proof)
    request.session[_SESSION_MARKER] = marker
    timeout = min(SessionManager.authorization_timeout(), RESPONSE_MAX_AGE)
    pending = {
        'realm': realm,
        'session': request.session.session_key,
        'relay': relay,
        'acs': acs,
        'request_id': request_id,
        'settings': provider.settings_fingerprint,
        'destination': destination,
        'continuation': continuation,
        'expires_at': time() + timeout,
    }
    if not cache.add(marker, pending, timeout=timeout):
        return _oauth_failure('INVALID_STATE', PROVIDER)

    response = redirect(location)
    response['Referrer-Policy'] = 'no-referrer'
    response.set_cookie(_BROWSER_COOKIE, browser_proof, max_age=timeout, secure=True, httponly=True, samesite='None')
    return response


@csrf_exempt
@require_POST
@never_cache
@sensitive_post_parameters()
@sensitive_variables()
def assertion_consumer(request, realm):
    origin = _get_home_url(request)
    browser_proof = request.COOKIES.get(_BROWSER_COOKIE, '')
    if (not _same_origin(request, origin) or bool(request.GET) or realm not in realm_names()
            or request.content_type != 'application/x-www-form-urlencoded' or not _TOKEN.fullmatch(browser_proof)):
        return _oauth_failure('INVALID_STATE', PROVIDER)

    try:
        # The base64 payload plus percent-encoded padding must fit within this form limit.
        if int(request.META.get('CONTENT_LENGTH') or '0') > MAX_RESPONSE_BYTES * 2:
            return _oauth_failure('INVALID_CODE', PROVIDER)
        relays = request.POST.getlist('RelayState')
        responses = request.POST.getlist('SAMLResponse')
        if len(relays) != 1 or len(responses) != 1 or not _TOKEN.fullmatch(relays[0]):
            return _oauth_failure('INVALID_STATE', PROVIDER)
        with use_realm(realm):
            return _assertion(origin, realm, browser_proof, relays[0], responses[0])
    except Exception:
        return _oauth_failure('OAUTH_FAILED', PROVIDER)


@sensitive_variables()
def _assertion(origin, realm, browser_proof, relay, response):
    if not _available(realm):
        return _oauth_failure('INVALID_STATE', PROVIDER)
    marker = _cache_key('browser', browser_proof)
    pending = cache.get(marker)
    acs = saml_acs_url(origin, realm)
    if (not isinstance(pending, dict) or pending['realm'] != realm or pending['acs'] != acs
            or not constant_time_compare(pending['relay'], relay) or pending['expires_at'] <= time()
            or not cache.add(_cache_key('consume', browser_proof), True, timeout=_REPLAY_TIMEOUT)):
        return _oauth_failure('INVALID_STATE', PROVIDER)
    cache.delete(marker)
    provider = OAuthFactory.create_provider(PROVIDER)
    if provider.settings_fingerprint != pending['settings']:
        return _oauth_failure('INVALID_STATE', PROVIDER)
    subject, response_id, assertion_id = provider.identity(acs, pending['request_id'], response)
    for kind, value in (('response', response_id), ('assertion', assertion_id)):
        if not cache.add(_cache_key(kind, provider.issuer, value), True, timeout=_REPLAY_TIMEOUT):
            return _oauth_failure('INVALID_CODE', PROVIDER)
    timeout = ceil(pending['expires_at'] - time())
    if timeout <= 0 or not cache.add(_cache_key('complete', browser_proof),
                                   {**pending, 'subject': subject}, timeout=timeout):
        return _oauth_failure('INVALID_STATE', PROVIDER)

    # The top-level GET can carry the original Lax employee session after the IdP POST.
    handoff = redirect('saml_complete')
    handoff.status_code = 303
    handoff['Referrer-Policy'] = 'no-referrer'
    return handoff


@require_GET
@never_cache
@sensitive_variables()
def complete(request):
    origin = _get_home_url(request)
    browser_proof = request.COOKIES.get(_BROWSER_COOKIE, '')
    if not _same_origin(request, origin) or request.GET or not _TOKEN.fullmatch(browser_proof):
        return _oauth_failure('INVALID_STATE', PROVIDER)

    try:
        response = _complete(request, origin, browser_proof)
    except Exception:
        response = _oauth_failure('OAUTH_FAILED', PROVIDER)
    response.delete_cookie(_BROWSER_COOKIE, samesite='None')
    return response


@sensitive_variables()
def _complete(request, origin, browser_proof):
    key = _cache_key('complete', browser_proof)
    pending = cache.get(key)
    if (not isinstance(pending, dict) or pending['expires_at'] <= time()
            or not request.session.session_key or pending['session'] != request.session.session_key
            or request.session.get(_SESSION_MARKER) != _cache_key('browser', browser_proof)
            or pending['realm'] not in realm_names() or pending['destination'] not in OAUTH_DESTINATIONS):
        return _oauth_failure('INVALID_STATE', PROVIDER)

    with use_realm(pending['realm']):
        if (not _available(pending['realm']) or pending['acs'] != saml_acs_url(origin, pending['realm'])
                or not cache.add(_cache_key('finish', browser_proof), True, timeout=_REPLAY_TIMEOUT)):
            return _oauth_failure('INVALID_STATE', PROVIDER)
        cache.delete(key)
        request.session.pop(_SESSION_MARKER, None)
        provider = OAuthFactory.create_provider(PROVIDER)
        if provider.settings_fingerprint != pending['settings']:
            return _oauth_failure('INVALID_STATE', PROVIDER)
        with LDAPFactory.create_adapter() as adapter:
            identity = adapter.resolve_federated_identity(provider.directory_attribute, pending['subject'], namespace=PROVIDER)
        SessionManager.bind_oauth_identity(
            request, identity['username'], identity['stable_id'], pending['subject'], {'user_verified': True},
            provider=PROVIDER, continuation=pending['continuation'],
        )
        audit_logger.log_oauth_success(PROVIDER, identity['username'], {})
        response = _oauth_redirect(pending['destination'])
        response.sspp_metric_outcome = ('success', '')
        return response


@require_GET
@never_cache
def metadata(request, realm):
    origin = _get_home_url(request)
    if not _same_origin(request, origin) or realm not in realm_names():
        raise Http404
    with use_realm(realm):
        if PROVIDER not in enabled_providers() or OAuthFactory.login_for(PROVIDER) is None:
            raise Http404
        try:
            xml = OAuthFactory.create_provider(PROVIDER).metadata(saml_acs_url(origin, realm))
        except (ValueError, TypeError):
            raise Http404 from None
    return HttpResponse(xml, content_type='application/samlmetadata+xml')
