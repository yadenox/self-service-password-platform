from contextlib import redirect_stderr, redirect_stdout
from io import StringIO

from django.core.management.base import BaseCommand, CommandError

from utils import plugins
from utils.plugin_check import check_plugins


class Command(BaseCommand):
    help = 'Check installed plugin packages locally without the deployment configuration.'
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('--kind', choices=plugins.KINDS, help='Check only plugins of this kind.')
        parser.add_argument('--id', help='Check a single plugin of the selected kind.')

    def handle(self, *, kind, id, **options):
        if id is not None and (kind is None or not plugins._identifier(id)):
            raise CommandError('--id requires --kind and a valid plugin identifier.', returncode=2)
        # Imported providers can log or print during registration. Keep the report to fixed diagnostics.
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            try:
                results = check_plugins(kind=kind, identifier=id)
            except Exception:
                raise CommandError('Unable to check the plugin packages.') from None
        failures = {key: issues for key, issues in results.items() if issues}
        for key, issues in failures.items():
            self.stderr.write(f'{key}  {", ".join(issues)}')
        if failures:
            raise CommandError('Plugin checks failed.')
        scope = f' ({kind}/{id})' if id is not None else ''
        noun = 'plugin' if len(results) == 1 else 'plugins'
        self.stdout.write(self.style.SUCCESS(f'Checked {len(results)} {noun}{scope}.'))
