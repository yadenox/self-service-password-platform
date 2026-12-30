import json

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from apps.control.config_lifecycle import migrate_module_fields
from apps.control.config_store import ConfigStoreConflict, ConfigStoreError, ConfigStoreIntegrityError
from utils.audit_logger import AuditPersistenceError
from utils.config.config_manager import ConfigurationError


class Command(BaseCommand):
    help = "预演标准扩展模块的字段改名。指定 --apply 后才会发布。"
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("module", help="过渡版本中的标准扩展模块 ID。")
        parser.add_argument("--rename", action="append", required=True, metavar="旧字段=新字段",
                            help="填写同一模块中两个字段的完整路径。可多次指定。")
        parser.add_argument("--expected-version", type=int, required=True, help="预期的当前发布版本。")
        parser.add_argument("--apply", action="store_true", help="应用通过校验的改名方案并发布。")
        parser.add_argument("--json", action="store_true", help="输出 JSON 报告。")

    def handle(self, *args, **options):
        expected = options["expected_version"]
        if expected < 0:
            raise CommandError("版本号必须为非负整数。")
        try:
            report = migrate_module_fields(options["module"], options["rename"], expected_version=expected,
                                           apply=options["apply"])
        except ConfigStoreConflict:
            raise CommandError("当前发布版本已有变更，请重新预演。") from None
        except ConfigStoreIntegrityError:
            raise CommandError("无法核对当前配置版本，请先运行 managed_config_preflight。") from None
        except (AuditPersistenceError, DatabaseError, ConfigurationError):
            raise CommandError("无法迁移配置，请核对配置字段、管理数据库和审计状态。") from None
        except ConfigStoreError as error:
            raise CommandError(str(error)) from None

        if options["json"]:
            self.stdout.write(json.dumps(report, ensure_ascii=False))
        else:
            for step in report["mappings"]:
                self.stdout.write(f"{step['source']} → {step['target']}")
                if step["deployed"]:
                    self.stdout.write("部署 YAML 中仍有旧字段，请在切换前处理。")
            for issue in report["blocking_checks"]:
                location = issue.get("source", issue.get("path", issue["id"]))
                self.stdout.write(f"[需手动处理] {location}  {issue['message']}")
            self.stdout.write(f"当前发布版本 {report['published_version']}。")
        if report["blocking_checks"]:
            raise CommandError("字段改名未通过预检，请处理报告中的阻断项。")
