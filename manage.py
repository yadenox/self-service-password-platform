# -*- coding: utf-8 -*-
#!/usr/bin/env python
import os
import sys

if __name__ == '__main__':
    is_doctor = sys.argv[1:2] == ['doctor']
    is_plugin_check = sys.argv[1:2] == ['check_plugins']
    if is_doctor or is_plugin_check:
        sys.dont_write_bytecode = True
    if is_plugin_check:
        from utils.plugin_check import prepare_plugin_check_cli

        prepare_plugin_check_cli()
    try:
        from django.apps import apps
        from django.conf import settings
        from django.core.exceptions import ImproperlyConfigured
        from django.core.management import ManagementUtility, get_commands
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Are you sure it's installed and "
            "available on your PYTHONPATH environment variable? Did you "
            "forget to activate a virtual environment?"
        ) from exc

    if is_doctor or is_plugin_check:
        # Preflight must run before production settings validate the configuration.
        settings.configure(INSTALLED_APPS=['apps.password_manager'])
    else:
        os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

    class ConfigManagementUtility(ManagementUtility):
        bootstrap_commands = frozenset({
            'doctor', 'check_plugins', 'dbshell', 'migrate', 'makemigrations', 'showmigrations', 'sqlmigrate',
            'managed_config_status', 'managed_config_rollback', 'managed_config_preflight', 'managed_config_retire',
            'managed_config_migrate', 'managed_config_export', 'merge_deployment_changes', 'console_restart', 'help',
        })

        def fetch_command(self, subcommand):
            command = self.argv[1] if len(self.argv) > 1 else 'help'
            if subcommand == 'runserver':
                from django.core.servers.basehttp import ServerHandler, WSGIRequestHandler

                ServerHandler.server_software = None
                WSGIRequestHandler.server_version = 'SSPP'
                WSGIRequestHandler.sys_version = ''
                # config.wsgi disables debug pages. Keep runserver's existing dev
                # static-file behavior, including the explicit --nostatic opt-out.
                if settings.DEBUG and apps.is_installed('django.contrib.staticfiles') and '--nostatic' not in self.argv:
                    self.argv.append('--insecure')
            help_requested = self.argv[2:] in (['-h'], ['--help'])
            if (command not in self.bootstrap_commands and not help_requested
                    and apps.ready and apps.is_installed('apps.control') and subcommand in get_commands()):
                from utils.config.managed_runtime import activate_managed_config

                try:
                    activate_managed_config()
                except ImproperlyConfigured as error:
                    raise SystemExit(str(error)) from None
            return super().fetch_command(subcommand)

    ConfigManagementUtility(sys.argv).execute()
