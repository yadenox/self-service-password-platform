from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from utils.audit_logger import AuditPersistenceError
from utils.config.config_manager import ConfigurationError
from utils.config.managed_runtime import managed_config_enabled


class Command(BaseCommand):
    help = "以历史发布版本生成新的发布版本。目标版本号 0 表示恢复部署 YAML。"
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("version", type=int, help="要恢复的版本号，0 表示部署 YAML。")
        parser.add_argument("--expected-version", type=int, required=True, help="当前发布版本号，由 managed_config_status 查看。")

    def handle(self, *args, **options):
        from apps.control.config_store import ConfigStoreConflict, ConfigStoreError, ConfigStoreIntegrityError, rescue_rollback

        if not managed_config_enabled():
            raise CommandError("请启用控制台，并设置 SSPP_MANAGED_CONFIG=1。")
        version = options["version"]
        expected_version = options["expected_version"]
        if version < 0 or expected_version < 0:
            raise CommandError("版本号必须是非负整数。")
        try:
            published = rescue_rollback(version, expected_version=expected_version)
        except ConfigStoreConflict:
            raise CommandError("目标版本不存在或发布版本已变更，请用 managed_config_status 核对。") from None
        except (ConfigurationError, ConfigStoreIntegrityError):
            raise CommandError("目标版本无法通过校验，请核对部署配置和配置密钥。") from None
        except (AuditPersistenceError, DatabaseError, ConfigStoreError):
            raise CommandError("无法完成回退，请检查管理数据库和审计记录。") from None
        return f"已发布回退版本 {published}。请重启应用和持续运行的工作进程以加载此版本。"
