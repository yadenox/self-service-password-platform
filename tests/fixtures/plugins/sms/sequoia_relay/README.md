# Sequoia Relay 离线短信示例

Sequoia Relay 是虚构的短信服务商。这个示例通过现有短信接口接收验证码，仅接受保留的测试号码 `+1 202-555-0123`。消息保存在当前进程内存，重启即清空。

## 运行验证

在仓库根目录使用已经安装项目依赖的 Linux 或 WSL Python 环境运行。

```sh
# 在临时目录中验证插件从安装、配置到卸载的完整流程。
python -B -m unittest -v tests.test_dropin_plugin
```

测试把应用和正式插件复制到临时目录，再将本示例放入副本的 `plugins/sms/sequoia_relay/`。测试核对译文完整性，在独立进程中启动应用，走配置预览、应用和短信解锁流程，最后停用并移除插件。数据库、目录账号、凭据和短信消息均使用测试数据。

## 复制为新插件

在隔离的源码副本中验证时，把插件目录完整复制到 `plugins/sms/sequoia_relay/`，然后在该副本的根目录运行以下命令。应用启动时会按清单发现插件。

```sh
# 在应用源码副本中检查插件入口、Schema 和语言文件。
cp -R tests/fixtures/plugins/sms/sequoia_relay plugins/sms/
python -B manage.py check_plugins --kind sms --id sequoia_relay
```

自动测试会使用 `config.yaml.example` 的字段值配置短信解锁。手动演练时，在测试部署的 `config.yaml` 中合并同一片段，并提供合成的 `SSPP_SMS_SEQUOIA_RELAY_ACCESS_TOKEN` 环境变量。停用时先清理 `recovery.unlock` 对短信通道的引用，关闭 `sms.enabled`，切换到保留的 `sms.provider` 并清理 `sms.sequoia_relay` 字段，然后移除插件目录并重启应用。

## 文件对应关系

| 文件 | 用途 |
| --- | --- |
| `manifest.json` | 声明插件 ID、接口版本和验证码、账号找回能力。 |
| `provider.py` | 实现短信接口，使用进程内队列记录测试消息。 |
| `schema.json` | 声明设置项、线路选项和只写凭据。切换线路时需要提供新的凭据。 |
| `locales/` | 提供简体中文和英文的配置表单文本。 |
| `config.yaml.example` | 提供 YAML 配置片段，凭据使用环境变量引用。 |
| `tests/` | 覆盖保留测试号码投递和无效消息拒绝。 |

实现其他厂商时，将目录名、清单、适配器和 Schema 中的 ID 一同改为新插件的稳定 ID。按实际支持情况实现投递并声明能力，把凭据标记为只写，再为字段标签、帮助、分组和选项补齐两份语言文件。
