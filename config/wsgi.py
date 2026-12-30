import os

import django
from django.conf import settings
from django.core.handlers.wsgi import WSGIHandler

from apps.password_manager.apps import validate_ldap_startup
from utils.config.managed_runtime import activate_managed_config


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

django.setup(set_prefix=False)
activate_managed_config()
# Technical error pages disclose framework and runtime versions, even on dev hosts.
settings.DEBUG = False
validate_ldap_startup()
application = WSGIHandler()
