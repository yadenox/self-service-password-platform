"""Compatibility import for the existing larksuite test label."""

from plugins.authentication.larksuite.tests.test_signin import LarkSuiteLoginTests

__all__ = ['LarkSuiteLoginTests']
