import os
import re
from copy import deepcopy
from pathlib import Path

from django.views.decorators.debug import sensitive_variables

from utils.config.realms import _active_realm, use_realm
from utils.config.yaml_input import MAX_NATIVE_YAML_BYTES, ConfigYamlError, load_deployment_yaml, load_yaml_mapping


_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::([^}]*))?\}")
_REALM_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}\Z")
_UNSET = object()


class ConfigurationError(ValueError):
    def __init__(self, field, message):
        self.field = field
        self.detail = message
        super().__init__(f"{field}: {message}")


def _replace_env_vars(value, environ):
    if isinstance(value, dict):
        return {key: _replace_env_vars(item, environ) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_env_vars(item, environ) for item in value]
    if isinstance(value, str):
        return _ENV_REFERENCE.sub(
            lambda match: environ.get(match[1], match[2] or ""), value
        )
    return value


class ConfigManager:
    def __init__(self):
        self._config = {}

    @sensitive_variables()
    def load_config(self, config_file, environ=None):
        from utils.config.schema_runtime import control_config_modes

        try:
            with Path(config_file).open(encoding="utf-8") as stream:
                source = stream.read()
        except FileNotFoundError:
            raise ConfigurationError("configuration.file", "配置文件不存在") from None
        except (OSError, UnicodeError):
            raise ConfigurationError("configuration.file", "无法读取 UTF-8 配置文件") from None
        env = os.environ if environ is None else environ
        candidate = ConfigManager()
        try:
            candidate._config = load_deployment_yaml(source)
            native = control_config_modes(candidate, env)['SSPP_FILE_CONFIG']
            if native:
                candidate._config = load_yaml_mapping(source, max_bytes=MAX_NATIVE_YAML_BYTES)
            candidate._config = _replace_env_vars(candidate._config, env)
        except ConfigYamlError as error:
            raise ConfigurationError("configuration.yaml", str(error)) from None
        except RecursionError:
            raise ConfigurationError("configuration.yaml", "YAML 结构超出限制，请缩小编辑范围。") from None

        self._config = candidate._config
        self._yaml_source = source if native else ''

    def get(self, key_path, default=None):
        keys = key_path.split(".")
        if keys == ["auth", "providers"]:
            return self.enabled_providers()
        if keys == ["auth", "directory_login"]:
            return self.directory_login_enabled()
        if keys == ["auth", "provider"]:
            preferred = self._lookup(self._config, keys, "")
            enabled = self.enabled_providers()
            return preferred if preferred in enabled else next(iter(enabled), "")

        value = self._config
        if self.has_realms and keys[0] in ("ldap", "oauth_providers", "oauth", "recovery"):
            scoped = self._config["realms"][self.current_realm()]
            if keys[0] in ("ldap", "oauth_providers"):
                value = scoped
            elif keys[0] == "recovery" and "recovery" in scoped:
                value = scoped
            elif keys[0] == "oauth":
                fields = ["oauth", "user_identifier_mapping"]
                mapping = self._lookup(scoped, fields, None)
                if mapping is not None:
                    if keys[1:2] == ["user_identifier_mapping"]:
                        value = scoped
                    elif len(keys) == 1:
                        return {**self._lookup(self._config, ["oauth"], {}), "user_identifier_mapping": mapping}
        return self._lookup(value, keys, default)

    @staticmethod
    def _lookup(value, keys, default):
        for key in keys:
            if not isinstance(value, dict) or key not in value:
                return default
            value = value[key]
        return value

    def get_dict(self, key_path, default=None):
        if default is None:
            default = {}
        value = self.get(key_path)
        return value if isinstance(value, dict) else default

    def get_extension(self, module, field, default=_UNSET, *, realm=None):
        """Read a declared module field and apply its configured scope and default."""
        from utils.config.extensions import module_extensions

        extension = dict(module_extensions()).get(module)
        if extension is not None:
            for fields, scoped in ((extension.fields, False), (extension.realm_fields, True)):
                declaration = next((item for item in fields if item.path == field), None)
                if declaration is None:
                    continue
                keys = ["extensions", module, *field.split(".")]
                if scoped and self.has_realms:
                    realm = self.current_realm() if realm is None else realm
                    if realm not in self.realm_names():
                        raise ConfigurationError("realm", "目录域无效")
                    keys = ["realms", realm, *keys]
                return deepcopy(self._lookup(self._config, keys, declaration.default if default is _UNSET else default))
        return None if default is _UNSET else default

    @property
    def has_realms(self):
        return "realms" in self._config

    def realm_names(self):
        if not self.has_realms:
            return ["default"]
        realms = self._config["realms"]
        if not isinstance(realms, dict) or not realms:
            raise ConfigurationError("realms", "请至少配置一个目录域")
        if any(not isinstance(name, str) or not _REALM_NAME.fullmatch(name) for name in realms):
            raise ConfigurationError("realms", "目录域名称只允许小写字母、数字、下划线和连字符，最长 63 字符")
        return list(realms)

    def current_realm(self):
        names = self.realm_names()
        name = _active_realm.get()
        if name is None:
            return names[0]
        if name not in names:
            raise ConfigurationError("realm", "目录域无效")
        return name

    def realm_label(self, name):
        if name not in self.realm_names():
            raise ConfigurationError("realm", "目录域无效")
        return self._lookup(self._config, ["realms", name, "label"], name)

    def _global_providers(self):
        preferred = self._lookup(self._config, ["auth", "provider"], None)
        configured = self._lookup(self._config, ["auth", "providers"], [])
        return [preferred] if configured == [] and preferred else configured

    def enabled_providers(self):
        configured = self._global_providers()
        if self.has_realms:
            realm = self._config["realms"][self.current_realm()]
            configured = realm.get("providers", configured)
        return list(configured)

    def directory_login_enabled(self):
        configured = self._lookup(self._config, ["auth", "directory_login"], None)
        if self.has_realms:
            realm = self._config["realms"][self.current_realm()]
            configured = realm.get("directory_login", configured)
        return not self.enabled_providers() if configured is None else configured

    @staticmethod
    def _validate_providers(providers, field):
        from utils.oauth import OAuthFactory

        available = OAuthFactory.login_providers()
        if (not isinstance(providers, list)
                or any(not isinstance(provider, str) or provider not in available for provider in providers)
                or len(set(providers)) != len(providers)):
            raise ConfigurationError(field, "请选择已注册的外部认证入口，且每个入口只填写一次。纯 Web 可用空列表。")

        try:
            OAuthFactory.validate_client_markers(providers)
        except ValueError as exc:
            raise ConfigurationError(field, str(exc)) from None

    @staticmethod
    def _validate_directory_login(mapping, field):
        if "directory_login" in mapping and type(mapping["directory_login"]) is not bool:
            raise ConfigurationError(field, "此项必须为布尔值")

    def realm_error(self, name, error):
        if not self.has_realms or error.field.startswith("realms."):
            return error
        return ConfigurationError(f"realms.{name}.{error.field}", error.detail)

    def _validate_ldap(self):
        from utils.ldap.factory import LDAPFactory

        ldap_type = self.get("ldap.type", "ad")
        adapter = LDAPFactory.require_adapter_type(ldap_type)
        required = ["ldap.host"]
        if adapter.requires_domain:
            required.append("ldap.domain")
        for field in required:
            if not isinstance(self.get(field), str) or not self.get(field).strip():
                raise ConfigurationError(field, "此项必须为非空字符串")
        LDAPFactory.validate_configuration(ldap_type, self)

    def validate(self):
        from utils.oauth import OAuthFactory

        title = self.get("app.title")
        if not isinstance(title, str) or not title.strip():
            raise ConfigurationError("app.title", "此项必须为非空字符串")
        auth = self._config.get("auth", {})
        if not isinstance(auth, dict):
            raise ConfigurationError("auth", "此项必须为映射")
        preferred = auth.get("provider")
        if preferred not in (None, "") and (not isinstance(preferred, str) or OAuthFactory.login_for(preferred) is None):
            raise ConfigurationError("auth.provider", "请选择已注册的外部认证入口。纯 Web 可留空。")
        configured = self._global_providers()
        self._validate_providers(configured, "auth.providers")
        self._validate_directory_login(auth, "auth.directory_login")
        from utils.config.login import require_employee_login, validate_login
        validate_login(self)
        if not isinstance(self._config.get("recovery", {}), dict):
            raise ConfigurationError("recovery", "此项必须为映射")

        has_employee_login = False
        for name in self.realm_names():
            try:
                if self.has_realms:
                    realm = self._config["realms"][name]
                    if not isinstance(realm, dict):
                        raise ConfigurationError("configuration", "目录域必须为映射")
                    label = self.realm_label(name)
                    if not isinstance(label, str) or not label.strip():
                        raise ConfigurationError("label", "此项必须为非空字符串")
                    self._validate_providers(realm.get("providers", configured), "providers")
                    self._validate_directory_login(realm, "directory_login")
                    for field in ("ldap", "oauth_providers", "oauth", "recovery"):
                        if not isinstance(realm.get(field, {}), dict):
                            raise ConfigurationError(field, "此项必须为映射")
                with use_realm(name, config=self):
                    if self.directory_login_enabled() or self.enabled_providers():
                        has_employee_login = True
                    self._validate_ldap()
                    if type(self.get('oauth_providers.oidc.console_login', False)) is not bool:
                        raise ConfigurationError('oauth_providers.oidc.console_login', '请选择是否允许管理台登录。')
            except ConfigurationError as error:
                raise self.realm_error(name, error) from None

        require_employee_login(has_employee_login, 'realms' if self.has_realms else 'auth.providers')
        min_length = self.get("password_policy.min_length")
        if type(min_length) is not int or min_length <= 0:
            raise ConfigurationError("password_policy.min_length", "此项必须为正整数")
        return True

    def reload(self, config_file):
        self.load_config(config_file)

    def to_dict(self):
        return self._config.copy()


_config_manager = ConfigManager()


def init_config(config_file, environ=None):
    candidate = ConfigManager()
    candidate.load_config(config_file, environ)
    candidate.validate()
    _config_manager._config = candidate._config
    _config_manager._yaml_source = candidate._yaml_source
    return _config_manager


def get_config():
    return _config_manager
