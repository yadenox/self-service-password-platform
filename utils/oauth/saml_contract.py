"""Limits shared by the SAML response parser and the assertion consumer route."""

PROVIDER = 'saml'
MAX_RESPONSE_BYTES = 96 * 1024
RESPONSE_MAX_AGE = 300
