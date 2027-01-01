"""Compatibility import for the existing entra test label."""

from plugins.authentication.entra.tests.test_signin import EntraLoginTests

__all__ = ['EntraLoginTests']
