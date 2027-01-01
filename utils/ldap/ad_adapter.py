"""Compatibility import for the packaged Active Directory adapter."""

import sys

from plugins.directory.ad import provider


sys.modules[__name__] = provider
