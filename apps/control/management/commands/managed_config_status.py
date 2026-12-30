import json

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from utils.config.managed_runtime import managed_config_enabled


class Command(BaseCommand):
    help = "读取管理配置发布版本号，可在应用无法启动时使用。"
    requires_system_checks = []

    def handle(self, *args, **options):
        from apps.control.config_store import ConfigStoreError, get_published_version

        if not managed_config_enabled():
            raise CommandError("请启用控制台，并设置 SSPP_MANAGED_CONFIG=1。")
        try:
            version = get_published_version()
        except (DatabaseError, ConfigStoreError):
            raise CommandError("无法读取发布版本号，请确认管理数据库可用且已完成迁移。") from None
        return json.dumps({"published_version": version})
