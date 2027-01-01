from django.core.management.base import BaseCommand, CommandError

from apps.control.config_export import CONFIG_NAME, ENV_NAME, ConfigExportError, export_published_config


class Command(BaseCommand):
    help = '检查数据库发布配置能否迁移到 YAML，或在私有目录中生成候选文件。'
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('--expected-version', type=int, help='要求当前发布版本与指定版本号一致。')
        parser.add_argument('--output-dir', help='当前用户持有且权限为 0700 的候选文件输出目录。')
        parser.add_argument('--allow-drafts', action='store_true', help='存在未发布草稿时，仍允许导出已发布版本。')

    def handle(self, *args, **options):
        try:
            version, drafts, variables = export_published_config(
                expected_version=options['expected_version'], output_dir=options['output_dir'],
                allow_drafts=options['allow_drafts'],
            )
        except ConfigExportError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(f'发布版本 {version}，未发布草稿 {drafts} 份，外置环境变量 {variables} 项。')
        if options['output_dir'] is None:
            return '演练通过，候选配置与发布配置一致。'
        files = f'{CONFIG_NAME}、{ENV_NAME}' if variables else CONFIG_NAME
        return f'校验通过，已在输出目录生成 {files}。'
