from contextlib import contextmanager
from contextvars import ContextVar


_active_realm = ContextVar("sspp_directory_realm", default=None)
REALM_SESSION_KEY = "sspp_realm"


def current_realm() -> str:
    from utils.config import get_config

    return get_config().current_realm()


def realm_names() -> list[str]:
    from utils.config import get_config

    return get_config().realm_names()


def enabled_providers() -> list[str]:
    from utils.config import get_config

    return get_config().enabled_providers()


def directory_login_enabled() -> bool:
    from utils.config import get_config

    return get_config().directory_login_enabled()


def realm_label(name: str) -> str:
    from utils.config import get_config

    return get_config().realm_label(name)


@contextmanager
def use_realm(name: str, *, config=None):
    from utils.config import get_config
    from utils.config.config_manager import ConfigurationError

    config = get_config() if config is None else config
    if name not in config.realm_names():
        raise ConfigurationError("realm", "目录域无效")
    token = _active_realm.set(name)
    try:
        yield
    finally:
        _active_realm.reset(token)


class RealmMiddleware:
    _SELECTABLE_PATHS = {
        "/", "/changePassword", "/api/password/change", "/login", "/forgotPassword", "/recover",
        "/auth", "/auth/wework", "/auth/ding", "/auth/feishu", "/auth/oidc",
    }
    _CALLBACK_PARAMETERS = {"code", "state", "error", "error_description", "entry", "iss"}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.http import JsonResponse

        if request.path_info in ("/healthz", "/metrics"):
            return self.get_response(request)

        names = realm_names()
        previous = request.session.get(REALM_SESSION_KEY, names[0])
        if previous not in names:
            request.session.flush()
            previous = names[0]

        selection = []
        if request.path_info in self._SELECTABLE_PATHS and request.method in ("GET", "POST"):
            if not self._CALLBACK_PARAMETERS.intersection(request.GET):
                selection = request.GET.getlist("realm")
                if request.method == "POST":
                    selection += request.POST.getlist("realm")
        if len(selection) > 1 or (selection and selection[0] not in names):
            return JsonResponse({
                "success": False, "code": "INVALID_REALM", "message": "请选择有效的目录域。",
            }, status=400)

        selected = selection[0] if selection else previous
        with use_realm(selected):
            return self.get_response(request)
