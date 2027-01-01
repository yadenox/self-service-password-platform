"""Normalize phone numbers for SMS providers that use E.164."""

import re


def normalize_e164_mobile(value):
    if not isinstance(value, str):
        return None
    number = value.strip(' ')
    if len(number) > 32 or not re.fullmatch(r'\+[1-9](?:[ -]*[0-9]){1,14}', number):
        return None
    return number.replace(' ', '').replace('-', '')


def directory_e164_mobile(value):
    number = normalize_e164_mobile(value)
    return number, (number,) if number else ()


def mask_sms_number(number):
    if number.startswith('+'):
        return '+****' + (number[-4:] if len(number) >= 9 else '')
    return f'{number[:3]}****{number[-4:]}'
