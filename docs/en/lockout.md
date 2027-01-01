# Account lockout source analysis

[简体中文](../lockout.md) · **English** · [Documentation](README.md)

**Account Lockout Sources** (账号锁定来源) in the management console shows imported lockout events, daily trends, and repeat lockout counts. People with the `analyst` role can filter by time, account identifier, source identifier, and source status within a directory realm where they have access. Accounts and callers from the logs appear as pseudonymous identifiers scoped to that realm. [Management console roles](console.md#create-an-administrator-and-grant-roles)

## Export event 4740 from an AD domain controller

Run the following command on a domain controller where you have permission to read the security log. It writes event 4740 records from the last 24 hours of the local `Security` log to the current directory. Store the file in a restricted location. If the export exceeds the per-run limit, shorten the time range. The import process removes duplicates. [Get-WinEvent parameters](https://learn.microsoft.com/powershell/module/microsoft.powershell.diagnostics/get-winevent)

```powershell
$query = @{
    LogName = 'Security'
    ProviderName = 'Microsoft-Windows-Security-Auditing'
    Id = 4740
    StartTime = (Get-Date).AddHours(-24)
}
try {
    $events = @(Get-WinEvent -FilterHashtable $query -MaxEvents 5001 -ErrorAction Stop)
} catch {
    if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound,*') { throw }
    $events = @()
}

if ($events.Count -gt 5000) { throw '请缩短导出时间范围。' }
@('<Events>') + @($events | ForEach-Object { $_.ToXml() }) + @('</Events>') |
    Set-Content -LiteralPath ./lockouts.xml -Encoding utf8
```

In Windows event 4740 XML, `TargetDomainName` holds the value displayed as `Caller Computer Name` in Event Viewer. The application reads the caller from `CallerComputerName` or `TargetDomainName` in the same event. It uses `System/Computer` to detect duplicates and displays **Source missing** (来源缺失) when the caller field is empty. The caller may be an intermediary device. Consult the original logs to identify the actual endpoint. Import and analysis both work without connecting to any caller host named in the logs. [Microsoft's event 4740 reference](https://learn.microsoft.com/previous-versions/windows/it-pro/windows-10/security/threat-protection/auditing/event-4740) · [Event 4740 XML field mapping](https://www.microfocus.com/documentation/arcsight/arcsight-smartconnectors-8.4/pdfdoc/windows-eventlog-native-event-mappings/windows-eventlog-native-event-mappings.pdf#page=65)

Windows XML can contain a single `Event` or multiple standard events wrapped in `Events`. A log pipeline that uses JSON can supply a single object or an array. The example preserves the system fields and event data of one event 4740 record.

```json
{
  "Provider": "Microsoft-Windows-Security-Auditing",
  "Channel": "Security",
  "EventID": 4740,
  "EventRecordID": 1201,
  "TimeCreated": "2026-12-26T04:21:47.1234567Z",
  "Computer": "dc01.example.invalid",
  "EventData": {
    "TargetUserName": "test-employee",
    "TargetSid": "S-1-5-21-111-222-333-1042",
    "TargetDomainName": "test-workstation"
  }
}
```

## Import and retain lockout events

After enabling the management console and running the database migrations, an operator with access to the application runtime and original logs can import the events. First verify the realm the logs came from. Use `default` if the configuration has no named directory realms. The import command reads a local file and writes to the management database for the specified realm.

```sh
python manage.py import_lockouts ./lockouts.xml --realm default
python manage.py purge_lockouts --realm default
python manage.py purge_lockouts --realm default --apply
```

Each import is limited to 8 MiB and 5,000 records. It accepts UTF-8 and UTF-16 with a BOM. Event timestamps must include a time zone. The application validates the whole batch before importing it and rejects the entire batch if the format is invalid. Within a directory realm, it detects duplicates using the log server, record number, and event timestamp. Trends reflect the records in the management database that match the selected filters. If different domain controllers log the same lockout, their records are counted separately.

By default, imports skip events older than 30 days. Cleanup uses the same age cutoff. Run `purge_lockouts` first to preview the number of affected records, then add `--apply` to remove them. For a different retention period, supply the same `--retention-days` value to both import and cleanup. The accepted range is 1 to 365 days. Schedule regular cleanup according to your organization's retention policy.

The management database stores the directory realm, directory type, event timestamp, and keyed identifiers for the event, account, and source. For AD accounts, the application groups records by target SID when a valid SID is available and falls back to the account name otherwise. Reimporting old logs after rotating the Django signing key generates new identifiers. Avoid importing the same time range on both sides of a key rotation. The party that exports the logs retains the originals under the organization's policy. Management audit events record the number of imported or purged records and omit raw account names, hostnames, and file paths.

## Match a source to its original event

Operators with permission to read the original logs can use the 16-character account identifier shown in the management console to find matching records. Use `--source` to search by source identifier. The command reads only the specified file and local configuration. Use the same directory realm and Django signing key that were used for import.

```sh
python manage.py lookup_lockout ./lockouts.xml --realm default --account 0123456789abcdef
python manage.py lookup_lockout ./lockouts.xml --realm default --account 0123456789abcdef --show-raw
```

The command emits one JSON object per match, with the record's one-based position in the file, event timestamp, and source identifier. Add `--show-raw` to include the event record number and the caller in plain text. The caller is `null` if the source field was missing. Use this option in a controlled terminal where you are authorized to view the original records. The local audit stream records the directory realm, status, and match count for the query.

## Structured OpenLDAP events

If the collector can confirm that an account has been locked, it can generate the following JSON. `server` and `record_id` must be stable within the same log stream. Set `source` only when the lockout record explicitly identifies the source. Account names, server names, and source identifiers are used to group records within a directory realm. Directory account disable flags and ordinary authentication failures do not qualify as lockout events.

```json
{
  "schema": "sspp.openldap.lockout.v1",
  "event": "account_locked",
  "timestamp": "2026-12-26T04:21:47Z",
  "server": "ldap01.example.invalid",
  "record_id": "lockout-1201",
  "account": "test-employee",
  "source": null
}
```

To import into an OpenLDAP directory realm, use `import_lockouts` and pass the path to the JSON file. The collector should retain the original logs and field mapping rules so operators can verify the imported records later.
