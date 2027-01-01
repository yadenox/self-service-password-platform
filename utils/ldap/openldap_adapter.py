"""Compatibility import for the packaged OpenLDAP adapter."""

import sys

from plugins.directory.openldap import provider


sys.modules[__name__] = provider
