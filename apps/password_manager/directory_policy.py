"""Employee operation availability derived from the selected directory."""

from django.utils.translation import gettext_lazy

from utils.ldap.factory import LDAPFactory


OPERATION_UNSUPPORTED = 'DIRECTORY_OPERATION_UNSUPPORTED'
UNSUPPORTED_MESSAGE = gettext_lazy('当前目录未启用此操作，请联系 IT 服务台。')


def operation_supported(operation, config=None):
    return LDAPFactory.supports(operation, config)
