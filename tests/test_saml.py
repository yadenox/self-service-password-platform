"""Compatibility import for the existing saml test label."""

from plugins.authentication.saml.tests.test_signin import SamlTests

__all__ = ['SamlTests']
