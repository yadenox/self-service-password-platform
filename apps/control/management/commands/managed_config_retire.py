import json

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from apps.control.config_lifecycle import retire_module
from apps.control.config_store import (
    ConfigStoreConflict, ConfigStoreDestinationError, ConfigStoreError, ConfigStoreIntegrityError,
)
from utils.audit_logger import AuditPersistenceError
from utils.config.config_manager import ConfigurationError


class Command(BaseCommand):
    help = "预演移除一个模块的托管配置。仅在指定 --apply 时发布退役版本。"
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("module", help="仍由当前应用版本声明的模块 ID。")
        parser.add_argument("--expected-version", type=int, required=True, help="要求当前发布版本与此版本号相符。")
        parser.add_argument("--apply", action="store_true", help="清理该模块的托管覆盖并发布。")
        parser.add_argument("--json", action="store_true", help="输出 JSON 报告。")

    def handle(self, *args, **options):
        version = options["expected_version"]
        if version < 0:
            raise CommandError("版本号必须为非负整数。")
        apply = options["apply"]
        try:
            report = retire_module(options["module"], expected_version=version, apply=apply)
        except ConfigStoreConflict:
            raise CommandError("当前发布版本已有变更，请重新预演。") from None
        except ConfigStoreDestinationError:
            raise CommandError("清理会影响凭据使用目标，请核对预演报告和部署配置。") from None
        except ConfigStoreIntegrityError:
            raise CommandError("无法核对当前配置版本，请先运行 managed_config_preflight。") from None
        except ConfigurationError:
            raise CommandError("清理后的配置未通过校验，请先核对依赖和部署配置。") from None
        except (AuditPersistenceError, DatabaseError):
            raise CommandError("无法读写管理配置，请检查数据库与审计状态。") from None
        except ConfigStoreError as error:
            raise CommandError(str(error)) from None

        if options["json"]:
            self.stdout.write(json.dumps(report, ensure_ascii=False))
            return
        self.stdout.write(f"{report['module']} 当前发布版本 {report['published_version']}。")
        paths = report["removed_paths" if apply else "affected_paths"]
        for path in paths:
            self.stdout.write(f"[{'已清理' if apply else '待清理'}] {path}")
        for path in report["deployment_paths"]:
            self.stdout.write(f"[待清理部署配置] {path}")
        for dependent in report["required_by"]:
            self.stdout.write(f"[需先停用] {dependent}")
        for item in report["blocking_checks"]:
            location = item.get("path", item["id"])
            self.stdout.write(f"[暂不能清理] {location}  {item['message']}")
        if report["affected_drafts"] or report["unverified_drafts"]:
            self.stdout.write("有草稿引用该模块或无法验证，请在配置中心查看。")
        for version in report["affected_versions"]:
            self.stdout.write(f"[依赖待退役模块的历史版本] {version}")
        for version in report["unverified_versions"]:
            self.stdout.write(f"[无法验证的历史版本] {version}")
        if report["ready_to_remove"]:
            self.stdout.write("已发布和部署配置中无待清理项。移除模块前，请用目标版本运行发布配置预检。")
