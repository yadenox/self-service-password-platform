# 账号锁定来源分析

**简体中文** · [English](en/lockout.md) · [文档首页](README.md)

控制台的「账号锁定来源」展示已导入的锁定事件、每日趋势和重复锁定次数。具有 `analyst` 角色的人员可在授权目录域内，按时间、账号代号、来源代号和来源状态筛选。账号和日志调用方均以该域内的代号显示。[控制台角色](console.md#创建管理员并授权)

## 从 AD 域控导出 4740 事件

在有权限读取安全日志的域控上运行以下命令。它把本机 `Security` 日志中最近 24 小时的 4740 事件写到当前目录。请将文件保存到受控位置。超出单次导出上限时缩短时间段，导入时会去重。[Get-WinEvent 参数](https://learn.microsoft.com/powershell/module/microsoft.powershell.diagnostics/get-winevent)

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

Windows 的 4740 XML 用 `TargetDomainName` 保存事件查看器中的 `Caller Computer Name`。应用从同一事件的 `CallerComputerName` 或 `TargetDomainName` 读取调用方。`System/Computer` 用于去重，调用方字段空缺时显示「来源缺失」。调用方可能是中转设备，定位实际终端还需结合原始日志。分析和导入均无需连接日志中的调用方主机。[微软的 4740 事件说明](https://learn.microsoft.com/previous-versions/windows/it-pro/windows-10/security/threat-protection/auditing/event-4740) · [4740 XML 字段映射](https://www.microfocus.com/documentation/arcsight/arcsight-smartconnectors-8.4/pdfdoc/windows-eventlog-native-event-mappings/windows-eventlog-native-event-mappings.pdf#page=65)

Windows XML 可包含单个 `Event`，也可用 `Events` 包裹多条标准事件。日志管道如果使用 JSON，可提交单个对象或数组。下列示例保留了同一条 4740 的系统字段和事件数据。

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

## 导入和保留

启用控制台并完成数据库迁移后，由有权限访问应用运行环境和原始日志的运维人员执行导入。先核对日志所属域。未配置命名目录域时使用 `default`。导入读取本地文件并写入指定域的管理数据库。

```sh
python manage.py import_lockouts ./lockouts.xml --realm default
python manage.py purge_lockouts --realm default
python manage.py purge_lockouts --realm default --apply
```

单次导入上限为 8 MiB、5000 条，支持 UTF-8 和带 BOM 的 UTF-16。事件时间须包含时区。导入先校验全批，格式无效时整批拒绝。应用在同一目录域内按日志服务器、记录号和事件时间去重。趋势反映管理库中符合所选条件的事件。同一次锁定如果由不同域控各自记录，会分开计数。

导入默认跳过 30 天以前的事件。清理使用相同时间界限，先运行 `purge_lockouts` 核对预览条数，再加 `--apply` 执行。需要采用其他周期时，导入和清理都使用相同的 `--retention-days`，取值为 1 到 365。请按组织的保留周期安排定期清理。

管理数据库保存目录域、目录类型、事件时间以及带密钥生成的事件、账号和来源代号。AD 账号优先按目标 SID 归并，缺少有效 SID 时使用账号名。轮换 Django 签名密钥后，同一批旧日志重新导入会生成新代号。尽量避免在轮换前后重复导入同一时间段。原始日志由导出方按组织策略保管。管理审计记录导入与清理条数，省略原始账号、主机和文件路径。

## 用原始事件核对来源

有权限读取原始日志的运维人员，可用控制台显示的 16 位账号代号查找对应记录，也可用 `--source` 按来源代号查询。命令只读取指定文件和本地配置，需要使用导入时的目录域和 Django 签名密钥。

```sh
python manage.py lookup_lockout ./lockouts.xml --realm default --account 0123456789abcdef
python manage.py lookup_lockout ./lockouts.xml --realm default --account 0123456789abcdef --show-raw
```

输出为逐条 JSON，包含从 1 开始的文件内序号、事件时间和来源代号。加 `--show-raw` 会额外显示事件记录号和调用方明文，调用方缺失时为 `null`。请在有权查看原始记录的受控终端使用该选项。查询会在本地审计流记录目录域、状态和匹配条数。

## OpenLDAP 结构化事件

采集端能够确认某个账号已锁定时，可以生成下列 JSON。`server` 和 `record_id` 需要在同一日志流中稳定，`source` 只有在同一条锁定记录明确提供来源时才填写。账号名、服务器名和来源代号用于相同目录域内的归并。目录禁用属性和普通认证失败不能转换成此类事件。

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

向 OpenLDAP 目录域导入时沿用 `import_lockouts`，将文件参数换成 JSON 路径。采集端应保留原始日志和字段转换规则，以便后续核对。
