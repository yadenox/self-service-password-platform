"""Compatibility import for the existing oidc test label."""

from plugins.authentication.oidc.tests.test_signin import OIDCLoginTests

__all__ = ['OIDCLoginTests']
