"""Compatibility imports for the existing workplace sign-in test label."""

from plugins.authentication.lineworks.tests.test_signin import LineWorksSignInTests
from plugins.authentication.slack.tests.test_signin import SlackSignInTests

__all__ = ['LineWorksSignInTests', 'SlackSignInTests']
