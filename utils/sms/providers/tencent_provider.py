"""Compatibility import for the bundled SMS plugin."""

from utils.sms.providers import _load_legacy_sms_provider

_load_legacy_sms_provider(__name__)
