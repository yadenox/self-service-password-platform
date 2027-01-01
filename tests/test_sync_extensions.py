"""Synchronous discovery must reject callbacks that would return deferred work."""
from dataclasses import replace
import re
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.password_manager.office_notifications import (
    OfficeMessageAdapter, OfficeMessageExtension, office_message_adapters, office_message_rejections,
)
from utils.config.extensions import ConfigExtension, _valid_extension
from utils.config.managed import ManagedField
from utils.oauth.factory import OAuthFactory


class DeferredCallbacksTests(SimpleTestCase):
    def test_async_config_validators_do_not_pass_registration(self):
        async def validate(config, path, *, capability):
            raise AssertionError('must not be invoked')

        class AsyncField:
            async def __call__(self, value):
                return True

        field = ManagedField('label', 'Label')
        config = ConfigExtension('Example', fields=(field,))
        for kind in ('module', 'oauth', 'sms'):
            with self.subTest(kind=kind):
                self.assertTrue(_valid_extension(config, kind=kind))
                self.assertFalse(_valid_extension(replace(config, validate=validate), kind=kind))
                self.assertFalse(_valid_extension(
                    replace(config, fields=(replace(field, validator=AsyncField()),)), kind=kind,
                ))

    def test_login_rejects_deferred_account_status(self):
        async def active(user):
            yield False

        def deferred(user):
            yield False

        for callback in (active, deferred):
            with self.subTest(callback=callback), self.assertRaises(ValueError):
                replace(OAuthFactory.login_for('feishu'), active=callback).validate_declaration()

    def test_deferred_office_adapter_is_isolated(self):
        class Adapter(OfficeMessageAdapter):
            message_extension = OfficeMessageExtension(
                label='Fixture', capabilities=frozenset({'expiry'}), recipient_pattern=re.compile(r'person'),
                credential_fields=(ManagedField('client', 'Client'),), scope_fields=('client',),
            )

            def deliver(self, recipient, message):
                return 'accepted', ''

        class InvalidDelivery(Adapter):
            message_extension = Adapter.message_extension

            async def deliver(self, recipient, message):
                yield 'accepted', ''

        class InvalidInit(Adapter):
            message_extension = Adapter.message_extension

            async def __init__(self, credentials):
                pass

        candidates = [('fixture', Adapter), ('bad_send', InvalidDelivery), ('bad_init', InvalidInit)]
        office_message_adapters.cache_clear()
        self.addCleanup(office_message_adapters.cache_clear)
        with (
            patch('utils.plugins.provider_classes', return_value=()),
            patch('apps.password_manager.office_notifications.discover_provider_classes', return_value=candidates),
        ):
            self.assertEqual(set(office_message_adapters()), {'fixture'})
            self.assertEqual(set(office_message_rejections()), {'bad_send', 'bad_init'})
