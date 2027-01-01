import unittest

from ..provider import SequoiaRelayProvider


class SequoiaRelayContractTests(unittest.TestCase):
    def test_verification_accepts_reserved_number(self):
        provider = SequoiaRelayProvider()
        success, receipt = provider.send_verification_code('+1 202-555-0123', '123456')
        self.assertTrue(success)
        delivery, = provider.deliveries
        self.assertEqual(delivery['id'], receipt)
        self.assertEqual(delivery['route'], 'primary')
        self.assertEqual(delivery['recipient'], '+12025550123')
        self.assertIn('123456', delivery['text'])

    def test_rejects_other_numbers_and_malformed_codes(self):
        provider = SequoiaRelayProvider()
        for number, code in (('+12025550124', '123456'), ('555', '123456'), ('+12025550123', 'abcdef')):
            with self.subTest(number=number, code=code):
                success, _ = provider.send_verification_code(number, code)
                self.assertFalse(success)
        self.assertFalse(provider.deliveries)
