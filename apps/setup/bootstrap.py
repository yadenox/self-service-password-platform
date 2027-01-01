"""Initialize the first console administrator in a separate process."""

import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Mapping
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

# This worker imports before settings exist. Use the backend marker directly so it
# never tries to read USE_I18N while defining its error protocol.
from django.utils.translation.trans_real import gettext_noop


_PROJECT_DIR = Path(__file__).resolve().parents[2]
_BOOTSTRAP_TIMEOUT = 120
_MAX_INPUT_BYTES = 2 * 1024 * 1024
_SQLITE_LOCK_SUFFIX = '.sspp-bootstrap-lock'
_POSTGRES_LOCK_ID = 0x53535050424F4F54
_ACTIVATION_CODE = re.compile(r'[A-Za-z0-9_-]{43}')
_ERRORS = {
    'INVALID_INPUT': (20, gettext_noop('配置或管理员账号格式不正确。')),
    'INVALID_PASSWORD': (21, gettext_noop('请输入符合管理控制台密码策略的 12 至 1024 个字符。')),
    'PREFLIGHT_FAILED': (22, gettext_noop('生产预检未通过，请核对配置和目录连接。')),
    'ALREADY_INITIALIZED': (23, gettext_noop('目标数据库已有部署数据，无法通过向导初始化。')),
    'SETUP_IN_PROGRESS': (24, gettext_noop('目标数据库正在初始化，请先核对现有任务。')),
    'DATABASE_FAILED': (25, gettext_noop('数据库初始化失败，请先核对数据库状态。')),
    'UNKNOWN_RESULT': (26, gettext_noop('无法确认初始化结果。请先核对数据库和管理员账号，再决定如何处理。')),
}


class BootstrapError(RuntimeError):
    """An error safe to display in the setup wizard."""

    def __init__(self, code):
        self.code = code if code in _ERRORS else 'UNKNOWN_RESULT'
        super().__init__(_ERRORS[self.code][1])


def _checked_inputs(config_yaml, administrator, password):
    if (
        not isinstance(config_yaml, str) or not config_yaml.strip() or len(config_yaml) > 128 * 1024
        or not isinstance(administrator, str) or not administrator.strip()
        or len(administrator.strip()) > 150 or not administrator.strip().isprintable()
    ):
        raise BootstrapError('INVALID_INPUT')
    if not isinstance(password, str) or not 12 <= len(password) <= 1024:
        raise BootstrapError('INVALID_PASSWORD')
    return administrator.strip()


def _process_environment():
    # Credentials are passed on stdin. Preserve only process environment needed by the OS.
    names = {'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'LANG', 'LC_ALL', 'LC_CTYPE'}
    return {key: value for key, value in os.environ.items() if key.upper() in names}


def run_bootstrap(config_yaml: str, administrator: str, password: str, environ: Mapping[str, str]) -> str:
    """Recheck and apply the generated setup config without loading app settings in the wizard."""
    administrator = _checked_inputs(config_yaml, administrator, password)
    try:
        from apps.setup.wizard import deployment_environ

        payload = json.dumps({
            'config_yaml': config_yaml,
            'administrator': administrator,
            'password': password,
            'environ': deployment_environ(environ),
        }, ensure_ascii=False).encode('utf-8')
    except Exception:
        raise BootstrapError('INVALID_INPUT') from None
    if len(payload) > _MAX_INPUT_BYTES:
        raise BootstrapError('INVALID_INPUT')

    try:
        completed = subprocess.run(
            [sys.executable, '-E', '-s', '-B', '-m', 'apps.setup.bootstrap', '--worker'],
            cwd=_PROJECT_DIR, env=_process_environment(), input=payload,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=_BOOTSTRAP_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise BootstrapError('UNKNOWN_RESULT') from None
    if completed.returncode != 0:
        code = next((code for code, (status, _) in _ERRORS.items() if status == completed.returncode), 'UNKNOWN_RESULT')
        raise BootstrapError(code)
    if not isinstance(completed.stdout, bytes) or len(completed.stdout) != 43:
        raise BootstrapError('UNKNOWN_RESULT')
    try:
        activation_code = completed.stdout.decode('ascii')
    except UnicodeDecodeError:
        raise BootstrapError('UNKNOWN_RESULT') from None
    if not _ACTIVATION_CODE.fullmatch(activation_code):
        raise BootstrapError('UNKNOWN_RESULT')
    return activation_code


def _configure_application(config_yaml, environ):
    import django
    from django.conf import settings

    from utils.config import init_config
    from utils.config import django_defaults
    from utils.config.django_runtime import build_runtime_settings

    try:
        with TemporaryDirectory(prefix='sspp-bootstrap-') as temporary:
            config_path = Path(temporary) / 'config.yaml'
            fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write(config_yaml)
            config = init_config(config_path, environ)
        runtime = build_runtime_settings(config, {**environ, 'APP_ENV': 'prod', 'SSPP_MANAGED_CONFIG': '0'})
        if not runtime['CONTROL_ENABLED'] or runtime['DEBUG']:
            raise BootstrapError('PREFLIGHT_FAILED')
        defaults = {key: value for key, value in vars(django_defaults).items() if key.isupper()}
        settings.configure(**(defaults | runtime | {'LOGGING_CONFIG': None, 'LOGGING': {}}))
        django.setup()
    except BootstrapError:
        raise
    except Exception:
        raise BootstrapError('PREFLIGHT_FAILED') from None


def _checked_user(administrator, password):
    from django.contrib.auth import get_user_model
    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError

    model = get_user_model()
    field = model.USERNAME_FIELD
    username = model.normalize_username(administrator)
    user = model(**{field: username})
    try:
        setattr(user, field, model._meta.get_field(field).clean(username, user))
    except ValidationError:
        raise BootstrapError('INVALID_INPUT') from None
    try:
        validate_password(password, user=user)
    except ValidationError:
        raise BootstrapError('INVALID_PASSWORD') from None
    user.set_password(password)
    return user


@contextmanager
def _sqlite_lock(name):
    if not name or str(name) == ':memory:' or str(name).startswith('file:'):
        raise BootstrapError('DATABASE_FAILED')
    database = Path(name).resolve()
    lock = database.with_name(database.name + _SQLITE_LOCK_SUFFIX)
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise BootstrapError('SETUP_IN_PROGRESS') from None
    try:
        os.close(fd)
        yield
    finally:
        lock.unlink(missing_ok=True)


@contextmanager
def _database_lock(connection):
    if connection.vendor == 'sqlite':
        with _sqlite_lock(connection.settings_dict['NAME']):
            yield
        return
    if connection.vendor != 'postgresql':
        raise BootstrapError('DATABASE_FAILED')
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_try_advisory_lock(%s)', [_POSTGRES_LOCK_ID])
        if cursor.fetchone() != (True,):
            raise BootstrapError('SETUP_IN_PROGRESS')
    try:
        yield
    finally:
        # PostgreSQL releases the session lock when this worker closes its connection.
        connection.close()


def _initialize_database(user):
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from django.db import connections, transaction

    from apps.control.config_models import BootstrapState
    from apps.control.mfa import issue_console_activation
    from apps.control.permissions import bootstrap_roles, grant_role

    connection = connections['default']
    committing = False
    try:
        with _database_lock(connection):
            if connection.introspection.table_names():
                raise BootstrapError('ALREADY_INITIALIZED')
            call_command('migrate', database='default', interactive=False, verbosity=0)

            users = get_user_model()
            with transaction.atomic(using='default'):
                if connection.vendor == 'postgresql':
                    # Serialize with accounts created by normal management commands, too.
                    table = connection.ops.quote_name(users._meta.db_table)
                    with connection.cursor() as cursor:
                        cursor.execute(f'LOCK TABLE {table} IN SHARE ROW EXCLUSIVE MODE NOWAIT')
                BootstrapState.objects.create(pk=1)
                if users.objects.exists():
                    raise BootstrapError('ALREADY_INITIALIZED')
                bootstrap_roles()
                user.save(force_insert=True)
                grant_role(user, 'system')
                activation_code = issue_console_activation(user)
                if not isinstance(activation_code, str) or not _ACTIVATION_CODE.fullmatch(activation_code):
                    raise BootstrapError('DATABASE_FAILED')
                committing = True
        return activation_code
    except BootstrapError:
        raise
    except Exception:
        raise BootstrapError('UNKNOWN_RESULT' if committing else 'DATABASE_FAILED') from None


def _apply_setup(payload):
    from apps.setup.wizard import deployment_environ, preflight

    if not isinstance(payload, dict):
        raise BootstrapError('INVALID_INPUT')
    config_yaml = payload.get('config_yaml')
    password = payload.get('password')
    administrator = _checked_inputs(config_yaml, payload.get('administrator'), password)
    try:
        environ = deployment_environ(payload.get('environ'))
        checks = preflight(config_yaml, environ)
        if not checks or any(check.get('ok') is not True for check in checks):
            raise BootstrapError('PREFLIGHT_FAILED')
    except BootstrapError:
        raise
    except Exception:
        raise BootstrapError('PREFLIGHT_FAILED') from None

    _configure_application(config_yaml, environ)
    return _initialize_database(_checked_user(administrator, password))


def _private_result_pipe():
    try:
        return stat.S_ISFIFO(os.fstat(sys.stdout.fileno()).st_mode)
    except (AttributeError, OSError, ValueError):
        return False


def _worker():
    os.umask(0o077)
    if not _private_result_pipe():
        return _ERRORS['INVALID_INPUT'][0]
    try:
        with open(os.devnull, 'w', encoding='utf-8') as discarded, redirect_stdout(discarded), redirect_stderr(discarded):
            raw = sys.stdin.buffer.read(_MAX_INPUT_BYTES + 1)
            if len(raw) > _MAX_INPUT_BYTES:
                raise BootstrapError('INVALID_INPUT')
            try:
                payload = json.loads(raw)
            except (UnicodeError, ValueError):
                raise BootstrapError('INVALID_INPUT') from None
            activation_code = _apply_setup(payload)
        if not isinstance(activation_code, str) or not _ACTIVATION_CODE.fullmatch(activation_code):
            raise BootstrapError('UNKNOWN_RESULT')
        sys.stdout.write(activation_code)
        sys.stdout.flush()
    except BootstrapError as error:
        return _ERRORS[error.code][0]
    except Exception:
        return _ERRORS['UNKNOWN_RESULT'][0]
    return 0


if __name__ == '__main__':
    raise SystemExit(_worker() if sys.argv[1:] == ['--worker'] else _ERRORS['INVALID_INPUT'][0])
