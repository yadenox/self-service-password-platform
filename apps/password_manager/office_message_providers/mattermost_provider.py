"""Compatibility import for the Mattermost notification provider."""

from utils.plugins import load_legacy_provider


load_legacy_provider(__name__)
