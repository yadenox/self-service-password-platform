from django.core.management.base import BaseCommand, CommandError

from apps.control.deployment_changes import DeploymentChangeError, write_deployment_candidate


class Command(BaseCommand):
    help = '将管理台导出的部署变更合并到当前原始 YAML，检查后生成新的候选文件。'
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('--changes', required=True, help='管理台下载的部署变更 YAML')
        parser.add_argument('--output', required=True, help='尚不存在的候选文件路径')

    def handle(self, *args, **options):
        try:
            write_deployment_candidate(options['changes'], options['output'])
        except DeploymentChangeError as error:
            raise CommandError(str(error)) from None
        self.stdout.write('已将通过部署基线静态检查的候选配置写入新文件。')
        return '尚未核对已发布配置、服务凭据和信任范围。切换目录主机或应用身份前，请逐项核对。'
