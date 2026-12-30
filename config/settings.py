import os
from copy import deepcopy
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from utils.config import init_config
from utils.config.config_manager import ConfigurationError
from utils.config.django_defaults import *
from utils.config.django_runtime import build_runtime_settings, config_path
from utils.config.managed_runtime import capture_yaml_baseline
from utils.logger_factory import LoggerFactory


TEMPLATES = deepcopy(TEMPLATES)
TEMPLATES[0]['OPTIONS']['context_processors'].append('apps.password_manager.branding.branding')

try:
    CONFIG_FILE = config_path(os.environ)
    _config = init_config(CONFIG_FILE)
    _yaml_settings = build_runtime_settings(_config, os.environ)
    globals().update(_yaml_settings)
    capture_yaml_baseline(_config, _yaml_settings)
except ConfigurationError as error:
    raise ImproperlyConfigured(str(error)) from None

LOGGING_CONFIG_FILE = os.environ.get(
    "APP_LOGGING_CONFIG_FILE", str(Path(BASE_DIR) / "conf" / "logging_config.yaml")
)
try:
    LoggerFactory.setup_logging(LOGGING_CONFIG_FILE)
except Exception:
    raise ImproperlyConfigured("无法加载日志配置，请检查配置文件和日志目录权限") from None

LOGGING_CONFIG = None
