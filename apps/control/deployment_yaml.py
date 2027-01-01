"""Edit deployable YAML without reading secrets into the management page."""

from pathlib import Path

from django.conf import settings
from django.db import DatabaseError
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.http.request import UnreadablePostError
from django.shortcuts import render
from django.utils.translation import get_language, gettext
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from .config_reference import example_path
from .permissions import console_access
from .presentation import error_message


_MAX_YAML_BYTES = 512 * 1024
_MAX_YAML_DEPTH = 32
_MAX_YAML_NODES = 50000


def _validation_error(message, *, status=400):
    return JsonResponse({'ok': False, 'message': message}, status=status)


@sensitive_variables()
def _validate_full_document(content):
    from .config_yaml import ConfigYamlError, load_yaml_mapping
    from .deployment_changes import DEPLOYMENT_CHANGE_KINDS

    try:
        data = load_yaml_mapping(content, max_bytes=_MAX_YAML_BYTES,
                                 max_depth=_MAX_YAML_DEPTH, max_nodes=_MAX_YAML_NODES)
    except ConfigYamlError as error:
        return _validation_error(error_message(error))
    if not data:
        return _validation_error(gettext('请填写至少一个配置项。'))
    if data.get('kind') in DEPLOYMENT_CHANGE_KINDS:
        return _validation_error(gettext('请选择「部署变更文件」进行校验。'))
    message = gettext('YAML 结构校验通过。有 %(count)d 个顶层配置项。') % {'count': len(data)}
    return JsonResponse({'ok': True, 'message': message})


@sensitive_variables()
def _validate_change_document(request, content):
    from utils.config.config_manager import ConfigurationError

    from . import config_store
    from .deployment_changes import DeploymentChangeError, validate_deployment_patch

    covered_paths = ()
    coverage_checked = True
    if request.console_managed_config:
        try:
            covered_paths = tuple(config_store.get_editor_state(request.user)['active_overrides'])
        except config_store.ConfigStoreAccessError:
            return _validation_error(gettext('当前账号无法核对托管覆盖。'), status=403)
        except (config_store.ConfigStoreError, ConfigurationError, DatabaseError):
            coverage_checked = False
    try:
        overlap = validate_deployment_patch(content, covered_paths=covered_paths)
    except DeploymentChangeError as error:
        return _validation_error(error_message(error))
    message = gettext('变更文件通过校验，可用原 YAML 合并。')
    if overlap:
        message += gettext('以下变更仍受已发布的托管配置覆盖。')
    elif not coverage_checked:
        message += gettext('暂时无法核对托管覆盖。')
    return JsonResponse({
        'ok': True, 'message': message,
        'covered_changes': [{'path': path, 'source': gettext('已发布托管覆盖')} for path in overlap],
    })


@sensitive_variables()
def _validate_document(request):
    if request.content_type != 'application/octet-stream':
        return _validation_error(gettext('请使用编辑器提交 UTF-8 YAML。'), status=415)
    document_type = request.GET.get('document', 'full')
    if document_type not in ('full', 'patch'):
        return _validation_error(gettext('请选择文件类型。'))
    try:
        source = request.read(_MAX_YAML_BYTES + 1)
        if len(source) > _MAX_YAML_BYTES:
            return _validation_error(gettext('YAML 文件不能超过 512 KiB。'), status=413)
        content = source.decode('utf-8-sig')
    except UnreadablePostError:
        return _validation_error(gettext('未能读取 YAML 请求内容。'))
    except UnicodeError:
        return _validation_error(gettext('请使用 UTF-8 编码。'))
    if document_type == 'patch':
        return _validate_change_document(request, content)
    return _validate_full_document(content)


def _example_document():
    filename = example_path(get_language()).name
    try:
        source = (Path(settings.BASE_DIR) / 'conf' / filename).read_bytes()
    except OSError:
        raise Http404 from None
    response = HttpResponse(source, content_type='application/yaml; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@sensitive_variables()
def _current_document():
    from .deployment_changes import DeploymentChangeError, build_deployment_patch

    try:
        source = build_deployment_patch()
    except DeploymentChangeError as error:
        return _validation_error(error_message(error))
    response = HttpResponse(source, content_type='application/yaml; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="sspp-deployment-changes.yaml"'
    return response


@never_cache
@sensitive_post_parameters()
@console_access('system', recent='always')
@require_http_methods(('GET', 'POST'))
@csrf_protect
def deployment_yaml(request):
    if request.console_file_config:
        from django.http import Http404
        raise Http404
    if not request.console_mfa_required:
        return HttpResponseForbidden(gettext('请先启用管理台多因素验证。'))
    if request.method == 'POST':
        return _validate_document(request)
    if request.GET.get('source') == 'example':
        return _example_document()
    if request.GET.get('source') == 'current':
        return _current_document()
    return render(request, 'control/deployment_yaml.html', {'max_yaml_bytes': _MAX_YAML_BYTES})
