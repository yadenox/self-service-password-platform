import re
from uuid import UUID

from django.http import Http404, JsonResponse
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST

from apps.control import config_store
from apps.control.permissions import console_access
from apps.control.views import _credential_attempt_allowed
from utils.audit_logger import get_audit_logger
from utils.config.config_manager import ConfigurationError
from utils.config.realms import realm_names, use_realm
from utils.ldap.factory import LDAPFactory
from utils.ldap.security_validator import LDAPSecurityValidator
from utils.logger_factory import get_logger


logger = get_logger(__name__)
_FORM_TYPES = ('application/x-www-form-urlencoded', 'multipart/form-data')
_FAILED = gettext_lazy('目录连接、员工查询基准或服务账号组检查未通过，请核对运行配置。')
_DRAFT_FAILED = gettext_lazy('草稿的目录连接、员工查询基准或服务账号组检查未通过，请核对已保存的配置。')
_DRAFT_CONFLICT = gettext_lazy('草稿或发布版本已有变更，请刷新页面后检查已保存的草稿。')
_DRAFT_FIELDS = {'mode', 'realm', 'draft_token', 'expected_version'}


def _result(request, realm, outcome, message, *, status=200, wait=0, endpoint=None, mode=None):
    try:
        get_audit_logger().log_admin_event(
            'config_directory_check', outcome, realm=realm, username=request.user.get_username(),
            object_id='draft' if mode == 'draft' else '',
        )
    except Exception:
        logger.warning('无法记录托管目录连接检查事件')
    data = {'success': outcome == 'success', 'message': str(message), 'realm': realm}
    if mode == 'draft':
        data['mode'] = mode
    if endpoint is not None:
        data['endpoint'] = endpoint
    response = JsonResponse(data, status=status)
    if wait:
        response['Retry-After'] = str(wait)
    return response


@sensitive_variables()
def _draft_inputs(post):
    version = post['expected_version']
    token = post['draft_token']
    if not re.fullmatch(r'0|[1-9][0-9]{0,18}', version) or int(version) > 2**63 - 1 or len(token) != 36:
        raise ValueError
    if str(UUID(token)) != token:
        raise ValueError
    return int(version), token


@sensitive_variables()
def _probe_directory(config=None):
    options = {} if config is None else {'config': config}
    with LDAPFactory.create_adapter(read_only=True, **options) as adapter:
        if config is not None and adapter.connection_info()['role'] != 'primary':
            return None
        if adapter.probe_base() is not True:
            return None
        validator = LDAPSecurityValidator(adapter, **options)
        validator.enabled = True
        validator.validation_mode = 'strict'
        valid, _ = validator.validate_service_account()
        return adapter.connection_info()['role'] if valid is True else None


@sensitive_post_parameters()
@console_access('system', recent=True)
@require_POST
@csrf_protect
@sensitive_variables()
def check_directory(request):
    if not request.console_managed_config:
        raise Http404

    realms = realm_names()
    realm = request.console_realm or realms[0]
    mode = request.POST.get('mode')
    if request.console_file_config and mode == 'draft':
        raise Http404
    fields = request.POST.keys() - {'csrfmiddlewaretoken'}
    if (request.GET or request.FILES or (request.content_type not in _FORM_TYPES and request.body)
            or any(len(values) != 1 for _, values in request.POST.lists())
            or (mode == 'draft' and fields != _DRAFT_FIELDS)
            or (mode != 'draft' and fields - {'realm'})):
        return _result(request, realm, 'denied', gettext('请通过配置中心提交目录检查。'), status=400, mode=mode)
    selected = request.POST.get('realm', realm)
    if selected not in realms:
        return _result(request, realm, 'denied', gettext('请选择已部署的目录域。'), status=400, mode=mode)
    realm = selected
    if mode == 'draft':
        try:
            expected_version, draft_token = _draft_inputs(request.POST)
        except ValueError:
            return _result(request, realm, 'denied', gettext('请刷新页面后检查已保存的草稿。'), status=400, mode=mode)

    failed = _DRAFT_FAILED if mode == 'draft' else _FAILED
    with use_realm(realm):
        try:
            allowed, wait = _credential_attempt_allowed(request, f'directory-check:{realm}', request.user.pk)
            if not allowed:
                return _result(request, realm, 'denied', gettext('检查过于频繁，请稍后再试。'), status=429, wait=wait,
                               mode=mode)
            if mode == 'draft':
                try:
                    candidate = config_store.draft_candidate(
                        request.user, expected_version=expected_version, draft_token=draft_token,
                    )
                except config_store.ConfigStoreAccessError:
                    return _result(request, realm, 'denied', gettext('当前账号无法检查草稿。'), status=403, mode=mode)
                except (config_store.ConfigStoreConflict, config_store.ConfigStoreIntegrityError, ConfigurationError):
                    return _result(request, realm, 'denied', _DRAFT_CONFLICT, status=409, mode=mode)
                if realm not in candidate.realm_names():
                    return _result(request, realm, 'denied', _DRAFT_CONFLICT, status=409, mode=mode)
                with use_realm(realm, config=candidate):
                    candidate.get_dict('ldap')['read_hosts'] = []
                    endpoint = _probe_directory(candidate)
            else:
                endpoint = _probe_directory()
        except Exception:
            logger.warning('托管配置的目录连接检查暂不可用')
            return _result(request, realm, 'failure', failed, status=503, mode=mode)

    if endpoint not in ('primary', 'replica') or (mode == 'draft' and endpoint != 'primary'):
        return _result(request, realm, 'failure', failed, status=503, mode=mode)
    source = gettext('草稿主目录') if mode == 'draft' else gettext('只读副本') if endpoint == 'replica' else gettext('主目录')
    message = gettext('%(source)s的连接、员工查询基准和服务账号组检查通过。') % {'source': source}
    return _result(request, realm, 'success', message, endpoint=endpoint, mode=mode)
