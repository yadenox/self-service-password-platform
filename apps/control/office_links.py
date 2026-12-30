"""Associate already verified directory identities with office app recipients."""

import json
import logging
import re

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from utils.config import get_config
from utils.config.config_manager import ConfigurationError
from utils.format_username import EMAIL_FIELDS, get_user_is_active


logger = logging.getLogger(__name__)
_ENABLED = 'office_links.enabled'
_FERNET_KEY = 'office_links.fernet_key'
_SCOPE_FIELDS = {
    'wework': ('corp_id', 'agent_id'),
    'ding': ('corp_id', 'app_key', 'app_id'),
    'feishu': ('tenant_key', 'app_id'),
}
_SECONDARY_ID_FIELDS = {'wework': 'open_userid', 'ding': 'unionid', 'feishu': 'union_id'}
_MEMBER_ID = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.@-]{0,127}')
_FEISHU_OPEN_ID = re.compile(r'ou_[A-Za-z0-9_-]{1,125}')
_SCOPE_VALUE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')
_APP_NUMBER = re.compile(r'[0-9]{1,20}')


def _cipher(config):
    key = config.get(_FERNET_KEY, '')
    try:
        return Fernet(key.encode('ascii'))
    except (AttributeError, ValueError):
        raise ConfigurationError(_FERNET_KEY, '请配置独立的有效 Fernet 密钥') from None


def validate_office_links(config, *, control_enabled):
    enabled = config.get(_ENABLED, False)
    if type(enabled) is not bool:
        raise ConfigurationError(_ENABLED, '此项必须为布尔值')
    if enabled:
        if not control_enabled:
            raise ConfigurationError(_ENABLED, '可信办公账号关联需要启用控制台数据库')
        _cipher(config)


def _digest(purpose, *scope):
    value = json.dumps(scope, ensure_ascii=False, separators=(',', ':'))
    return salted_hmac(f'sspp.office-links.{purpose}', value, algorithm='sha256').hexdigest()


def _scope_value(provider, field, value):
    if (provider, field) in {('wework', 'agent_id'), ('ding', 'app_id')}:
        if type(value) in (int, str) and _APP_NUMBER.fullmatch(str(value)) and int(value) > 0:
            return str(int(value))
        return None
    return value if isinstance(value, str) and _SCOPE_VALUE.fullmatch(value) else None


def _configured_scope(config, realm, provider, stable_id):
    if (config.get(_ENABLED, False) is not True or not getattr(settings, 'CONTROL_ENABLED', False)
            or provider not in _SCOPE_FIELDS or not isinstance(stable_id, str) or not stable_id
            or realm != config.current_realm() or provider not in config.enabled_providers()):
        return None
    values = {
        field: _scope_value(provider, field, config.get(f'oauth_providers.{provider}.{field}'))
        for field in _SCOPE_FIELDS[provider]
    }
    if not all(values.values()):
        return None
    return values


def _valid_member(provider, value):
    pattern = _FEISHU_OPEN_ID if provider == 'feishu' else _MEMBER_ID
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _oauth_matches_scope(provider, client, scope):
    if client.provider_type != provider:
        return False
    if provider == 'feishu':
        return client.app_id == scope['app_id']
    app_field = 'agent_id' if provider == 'wework' else 'app_id'
    return (client.corp_id == scope['corp_id']
            and _scope_value(provider, app_field, getattr(client, app_field)) == scope[app_field])


def _matches_mail(profile, recipient):
    candidates = (profile.get(field) for field in EMAIL_FIELDS)
    return any(isinstance(value, str) and value.strip().casefold() == recipient for value in candidates)


def _verified_member(provider, oauth_id, profile, identifier, scope):
    if not isinstance(profile, dict) or not get_user_is_active(profile, provider):
        return None
    if provider == 'feishu':
        authorization = profile.get('raw_data')
        member = profile.get('open_id')
        if (not isinstance(authorization, dict) or authorization.get('open_id') != member
                or authorization.get('tenant_key') != scope['tenant_key']):
            return None
        known_identifiers = (member, profile.get('user_id'), profile.get('employee_no'))
    else:
        member = profile.get('userid')
        if member != oauth_id or profile.get('external_userid'):
            return None
        known_identifiers = (member,)

    if not _valid_member(provider, member) or not isinstance(identifier, str) or not identifier:
        return None
    mailbox = None
    if '@' in identifier:
        # The callback has also checked this entire mailbox against the directory object.
        mailbox = identifier.casefold()
        if not _matches_mail(profile, mailbox):
            return None
    elif identifier not in known_identifiers:
        return None

    secondary_id = profile.get(_SECONDARY_ID_FIELDS[provider])
    if not isinstance(secondary_id, str) or not _MEMBER_ID.fullmatch(secondary_id) or secondary_id == member:
        secondary_id = None
    if mailbox is None and secondary_id is None:
        return None
    return member, mailbox, secondary_id


def _store_link(realm, provider, scope_key, identity_key, member_key, cipher, payload):
    from .office_link_models import OfficeIdentityLink

    with transaction.atomic():
        candidates = OfficeIdentityLink.objects.select_for_update().filter(
            Q(identity_key=identity_key) | Q(member_key=member_key), scope_key=scope_key,
        ).order_by('pk')
        matches = list(candidates)
        if not matches:
            OfficeIdentityLink.objects.create(
                realm=realm, provider=provider, scope_key=scope_key, identity_key=identity_key,
                member_key=member_key, encrypted_member=cipher.encrypt(payload).decode('ascii'),
            )
            return True

        record = next((row for row in matches if row.identity_key == identity_key and row.member_key == member_key), None)
        if len(matches) == 1 and record is not None:
            if record.revoked_at is not None or record.conflicted_at is not None:
                return False
            try:
                same_proof = constant_time_compare(cipher.decrypt(record.encrypted_member.encode('ascii')), payload)
            except (InvalidToken, UnicodeError):
                same_proof = False
            if same_proof:
                record.last_verified_at = timezone.now()
                record.save(update_fields=('last_verified_at',))
                return True

        # A competing association makes the previously observed pair unsafe to use.
        conflicted_at = timezone.now()
        OfficeIdentityLink.objects.filter(
            pk__in=[row.pk for row in matches], revoked_at__isnull=True, conflicted_at__isnull=True,
        ).update(conflicted_at=conflicted_at, encrypted_member='')
        if record is None:
            OfficeIdentityLink.objects.create(
                realm=realm, provider=provider, scope_key=scope_key, identity_key=identity_key,
                member_key=member_key, conflicted_at=conflicted_at,
            )
        return False


def record_oauth_office_link(realm, stable_id, provider, client, oauth_id, profile, identifier):
    """Record an association after the callback has authorized a resolved directory object."""
    config = get_config()
    scope = _configured_scope(config, realm, provider, stable_id)
    if scope is None or not _oauth_matches_scope(provider, client, scope):
        return False
    verified = _verified_member(provider, oauth_id, profile, identifier, scope)
    if verified is None:
        return False
    member, mailbox, secondary_id = verified

    scope_key = _digest('scope', realm, provider, *scope.values())
    identity_key = _digest('identity', realm, stable_id)
    member_key = _digest('member', scope_key, member)
    payload = json.dumps([scope_key, identity_key, member, mailbox, secondary_id], separators=(',', ':')).encode()
    cipher = _cipher(config)
    try:
        return _store_link(realm, provider, scope_key, identity_key, member_key, cipher, payload)
    except IntegrityError:
        # A concurrent insert can win before there are any rows to lock. Re-evaluate its pair.
        return _store_link(realm, provider, scope_key, identity_key, member_key, cipher, payload)


def _live_profile_matches(provider, scope, member, mailbox, secondary_id):
    from utils.oauth import get_oauth_factory

    client = get_oauth_factory().create_provider(provider)
    if not _oauth_matches_scope(provider, client, scope):
        return False
    success, profile = client.get_user_detail_by_user_id(member)
    if success is not True or not isinstance(profile, dict) or not get_user_is_active(profile, provider):
        return False
    if provider == 'feishu':
        if profile.get('open_id') != member:
            return False
    else:
        names = ('userid', 'UserId', 'user_id') if provider == 'wework' else ('userid',)
        identifiers = [profile[field] for field in names if profile.get(field) not in (None, '')]
        if not identifiers or any(value != member for value in identifiers) or profile.get('external_userid'):
            return False
    if mailbox is not None and not _matches_mail(profile, mailbox):
        return False
    return secondary_id is None or profile.get(_SECONDARY_ID_FIELDS[provider]) == secondary_id


def _recipient_candidate(realm, stable_id, channel, directory_mail):
    try:
        config = get_config()
        provider = channel.provider
        scope = _configured_scope(config, realm, provider, stable_id)
        if scope is None or any(
            _scope_value(provider, field, channel.credentials.get(field)) != expected
            for field, expected in scope.items()
        ):
            return None
        from .office_link_models import OfficeIdentityLink

        scope_key = _digest('scope', realm, provider, *scope.values())
        identity_key = _digest('identity', realm, stable_id)
        active = OfficeIdentityLink.objects.filter(
            realm=realm, provider=provider, scope_key=scope_key, identity_key=identity_key,
            revoked_at__isnull=True, conflicted_at__isnull=True,
        )
        record = active.first()
        if record is None:
            return None
        payload = json.loads(_cipher(config).decrypt(record.encrypted_member.encode('ascii')))
        if not isinstance(payload, list) or len(payload) != 5 or payload[:2] != [scope_key, identity_key]:
            return None
        member, mailbox, secondary_id = payload[2:]
        if (not _valid_member(provider, member)
                or not constant_time_compare(record.member_key, _digest('member', scope_key, member))):
            return None
        if mailbox is None and secondary_id is None:
            return None
        if mailbox is not None and (not isinstance(directory_mail, str) or directory_mail.casefold() != mailbox):
            return None
        return active.filter(pk=record.pk), provider, scope, member, mailbox, secondary_id
    except Exception:
        logger.warning('可信办公收件人暂不可用')
    return None


def has_trusted_office_recipient(realm, stable_id, channel, *, directory_mail=None):
    """Report candidate availability for a dry run without disclosing an address or calling the platform."""
    return _recipient_candidate(realm, stable_id, channel, directory_mail) is not None


def resolve_trusted_office_recipient(realm, stable_id, channel, *, directory_mail=None):
    """Resolve a notification recipient for a freshly verified in-scope directory identity."""
    candidate = _recipient_candidate(realm, stable_id, channel, directory_mail)
    if candidate is None:
        return None
    active, provider, scope, member, mailbox, secondary_id = candidate
    try:
        if _live_profile_matches(provider, scope, member, mailbox, secondary_id) and active.exists():
            return member
    except Exception:
        logger.warning('可信办公收件人暂不可用')
    return None


def list_office_links(realm, *, stable_id=None):
    from .office_link_models import OfficeIdentityLink

    records = OfficeIdentityLink.objects.filter(realm=realm).only(
        'realm', 'provider', 'identity_key', 'created_at', 'last_verified_at', 'conflicted_at', 'revoked_at',
    )
    if stable_id is not None:
        records = records.filter(identity_key=_digest('identity', realm, stable_id))
    return records.order_by('-created_at', '-pk')


def revoke_office_link(realm, link_id):
    from .office_link_models import OfficeIdentityLink

    return bool(OfficeIdentityLink.objects.filter(realm=realm, pk=link_id, revoked_at__isnull=True).update(
        revoked_at=timezone.now(), encrypted_member='',
    ))
