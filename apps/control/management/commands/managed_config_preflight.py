import json

from django.core.management.base import BaseCommand, CommandError

from apps.control.config_lifecycle import preflight


class Command(BaseCommand):
    help = "只读检查已发布配置能否在当前应用版本运行，并列出不兼容的草稿和历史版本。"
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", help="输出 JSON 报告。")
        parser.add_argument("--expected-version", type=int, help="要求当前发布版本与此版本号相符。")
        parser.add_argument("--allow-uninitialized", action="store_true", help="允许托管配置库尚未完成首次初始化。")

    def handle(self, *args, **options):
        expected = options["expected_version"]
        if expected is not None and expected < 0:
            raise CommandError("版本号必须为非负整数。")
        report = preflight(expected_version=expected, allow_uninitialized=options["allow_uninitialized"])
        if options["json"]:
            self.stdout.write(json.dumps(report, ensure_ascii=False))
        else:
            self.stdout.write(f"当前发布版本 {report['published_version']}。")
            for item in report["checks"]:
                location = item.get("path", item["id"])
                if "revision" in item:
                    revision = item.get("version", item.get("base_version"))
                    location = f"{item['revision']} {revision} {location}"
                self.stdout.write(f"[{item['status'].upper()}] {location}  {item['message']}")
            self.stdout.write("发布配置预检通过。" if report["ok"] else "发布配置预检失败。")
        if not report["ok"]:
            raise CommandError("请根据预检报告处理发布配置。")
