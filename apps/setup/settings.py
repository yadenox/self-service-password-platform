import secrets
from pathlib import Path

from utils.i18n import LANGUAGES, LOCALE_PATHS


BASE_DIR = Path(__file__).resolve().parent
SECRET_KEY = secrets.token_urlsafe(48)
DEBUG = False
ALLOWED_HOSTS = ['127.0.0.1', 'localhost', '[::1]']
ROOT_URLCONF = 'apps.setup.urls'
INSTALLED_APPS = []
MIDDLEWARE = [
    'apps.setup.middleware.setup_response',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.locale.LocaleMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
]
TEMPLATES = [{
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'DIRS': [BASE_DIR / 'templates', BASE_DIR.parents[1] / 'templates'],
    'APP_DIRS': False,
    'OPTIONS': {
        'context_processors': ['django.template.context_processors.request'],
        'libraries': {'language_selector': 'utils.i18n.templatetags.language_selector'},
    },
}]
CACHES = {'default': {
    'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    'LOCATION': 'sspp-install-wizard',
}}
SESSION_ENGINE = 'django.contrib.sessions.backends.cache'
SESSION_COOKIE_NAME = 'sspp_setup_session'
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Strict'
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
CSRF_COOKIE_NAME = 'sspp_setup_csrf'
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = 'Strict'
CSRF_FAILURE_VIEW = 'apps.setup.views.csrf_failure'
DATA_UPLOAD_MAX_MEMORY_SIZE = 64 * 1024
DATA_UPLOAD_MAX_NUMBER_FIELDS = 128
DATA_UPLOAD_MAX_NUMBER_FILES = 0
LANGUAGE_CODE = 'zh-hans'
LANGUAGE_COOKIE_NAME = 'sspp_setup_language'
USE_TZ = True
