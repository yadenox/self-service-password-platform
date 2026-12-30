import json
import re
from dataclasses import dataclass
from datetime import timezone
from xml.etree import ElementTree

from django.utils.crypto import salted_hmac
from django.utils.dateparse import parse_datetime

from apps.control.lockout_models import LockoutEvent


MAX_BYTES = 8 * 1024 * 1024
MAX_EVENTS = 5000
EVENT_SCHEMA = '{http://schemas.microsoft.com/win/2004/08/events/event}'
AD_PROVIDER = 'Microsoft-Windows-Security-Auditing'
LOCKOUT_KEY_PREFIX = re.compile(r'[0-9a-f]{16,64}\Z')


class LockoutInputError(ValueError):
    pass


@dataclass(frozen=True)
class LockoutRecord:
    event: LockoutEvent
    record_id: int | str
    caller: str


def _key(realm, purpose, *values):
    message = json.dumps([realm, purpose, *values], ensure_ascii=False, separators=(',', ':'))
    return salted_hmac('sspp.lockout.v1', message, algorithm='sha256').hexdigest()


def _text(value, *, required=True):
    if value is None and not required:
        return ''
    if not isinstance(value, str) or len(value) > 255 or any(not char.isprintable() for char in value):
        raise LockoutInputError('事件字段格式错误。')
    value = value.strip()
    if value in ('', '-'):
        if not required:
            return ''
        raise LockoutInputError('事件缺少必填字段。')
    return value


def _event(realm, kind, timestamp, server, record_id, account, source):
    if not isinstance(timestamp, str) or len(timestamp) > 64:
        raise LockoutInputError('事件时间格式错误。')
    occurred_at = parse_datetime(timestamp)
    if occurred_at is None or occurred_at.utcoffset() is None:
        raise LockoutInputError('事件时间须包含时区。')
    occurred_at = occurred_at.astimezone(timezone.utc)
    source = _text(source, required=False)
    event = LockoutEvent(
        realm=realm,
        kind=kind,
        occurred_at=occurred_at,
        fingerprint=_key(realm, 'event', kind, _text(server).casefold(), record_id, occurred_at.isoformat()),
        account_key=_key(realm, 'account', kind, *account),
        source_key=_key(realm, 'source', kind, source.casefold()) if source else '',
    )
    return LockoutRecord(event, record_id, source)


def _ad_event(realm, record):
    data = record.get('EventData')
    if (record.get('EventID') not in (4740, '4740') or record.get('Version') not in (None, 0, '0')
            or record.get('Provider') != AD_PROVIDER
            or record.get('Channel') != 'Security' or not isinstance(data, dict)):
        raise LockoutInputError('文件中包含不受支持的 Windows 事件，请只导入 Security 4740。')
    record_id = str(record.get('EventRecordID'))
    if not re.fullmatch(r'[0-9]{1,20}', record_id) or not 0 < int(record_id) < 2**64:
        raise LockoutInputError('4740 事件缺少有效的 EventRecordID。')
    username = _text(data.get('TargetUserName')).casefold()
    sid = _text(data.get('TargetSid'), required=False).casefold()
    account = ('name', username)
    if sid != 's-1-0-0' and re.fullmatch(r's-1(?:-[0-9]+){2,16}', sid):
        account = ('sid', sid)
    # The version 0 event template stores the caller name in TargetDomainName.
    source = data.get('CallerComputerName', data.get('TargetDomainName'))
    return _event(
        realm, LockoutEvent.Kind.AD, record.get('TimeCreated'), record.get('Computer'), int(record_id), account, source,
    )


def _openldap_event(realm, record):
    if record.get('schema') != 'sspp.openldap.lockout.v1' or record.get('event') != 'account_locked':
        raise LockoutInputError('OpenLDAP 输入须使用约定的已锁定事件格式。')
    return _event(
        realm, LockoutEvent.Kind.OPENLDAP, record.get('timestamp'), record.get('server'),
        _text(record.get('record_id')), ('name', _text(record.get('account')).casefold()), record.get('source'),
    )


def _xml_records(document):
    # Decode the encoding before checking for declarations. Event files need no DTD.
    if re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', document, re.IGNORECASE):
        raise LockoutInputError('事件 XML 不接受 DTD 或实体定义。')
    root = ElementTree.fromstring(document)
    event_tag = f'{EVENT_SCHEMA}Event'
    if root.tag == event_tag:
        return [_xml_record(root)]
    if root.tag not in ('Events', f'{EVENT_SCHEMA}Events') or any(child.tag != event_tag for child in root):
        raise LockoutInputError('事件 XML 根元素须为 Windows Event 或 Events。')
    if len(root) > MAX_EVENTS:
        raise LockoutInputError('单个文件的事件数超出限制。')
    return [_xml_record(child) for child in root]


def _xml_record(node):
    system = node.find(f'{EVENT_SCHEMA}System')
    event_data = node.find(f'{EVENT_SCHEMA}EventData')
    if system is None or event_data is None:
        raise LockoutInputError('事件 XML 缺少 System 或 EventData。')
    fields = ('EventID', 'Version', 'Channel', 'Computer', 'EventRecordID')
    record = {field: system.findtext(f'{EVENT_SCHEMA}{field}') for field in fields}
    provider = system.find(f'{EVENT_SCHEMA}Provider')
    created = system.find(f'{EVENT_SCHEMA}TimeCreated')
    record['Provider'] = provider.get('Name') if provider is not None else None
    record['TimeCreated'] = created.get('SystemTime') if created is not None else None
    record['EventData'] = _unique_object(
        (item.get('Name'), item.text) for item in event_data.findall(f'{EVENT_SCHEMA}Data')
    )
    return record


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise LockoutInputError('同一条事件中出现了重复字段。')
        result[key] = value
    return result


def parse_lockout_records(raw, realm, kind):
    if len(raw) > MAX_BYTES:
        raise LockoutInputError('事件文件超过 8 MiB。')
    if kind not in LockoutEvent.Kind.values:
        raise LockoutInputError('目录类型没有对应的锁定事件格式。')
    try:
        encoding = 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
        document = raw.decode(encoding)
        if kind == LockoutEvent.Kind.AD and document.lstrip().startswith('<'):
            records = _xml_records(document)
        else:
            records = json.loads(document, object_pairs_hook=_unique_object)
            if isinstance(records, dict):
                records = [records]
        if not isinstance(records, list) or len(records) > MAX_EVENTS:
            raise LockoutInputError('一个文件最多包含 5000 条事件，请提交单个对象或数组。')
        if any(not isinstance(record, dict) for record in records):
            raise LockoutInputError('每条事件须为一个对象。')
        parser = _ad_event if kind == LockoutEvent.Kind.AD else _openldap_event
        return [parser(realm, record) for record in records]
    except LockoutInputError:
        raise
    except (ValueError, ElementTree.ParseError, OverflowError, RecursionError):
        raise LockoutInputError('无法读取事件文件，请检查格式、编码和事件时间。') from None


def read_lockout_file(path, realm, kind):
    try:
        if not path.is_file():
            raise OSError
        with path.open('rb') as stream:
            return parse_lockout_records(stream.read(MAX_BYTES + 1), realm, kind)
    except OSError:
        raise LockoutInputError('无法读取指定的事件文件。') from None
