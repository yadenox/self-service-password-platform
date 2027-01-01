from base64 import b64encode
from hashlib import sha256
from pathlib import Path

from django import forms
from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _, gettext_lazy
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods


ASSETS = Path(__file__).resolve().parent / 'assets'
SHARED_ASSETS = ASSETS.parents[2] / 'static'
AUTHORIZATION = 'setup_authorization'
VALUES = 'setup_values'
STAGE = 'setup_stage'
PREFLIGHT = 'setup_preflight'
STEPS = (
    ('site', gettext_lazy('站点'), gettext_lazy('站点地址'),
     gettext_lazy('设置员工访问密码自助服务时使用的 HTTPS 地址。')),
    ('directory', gettext_lazy('目录'), gettext_lazy('连接目录'),
     gettext_lazy('指定员工所在的目录范围。服务账号凭据由部署环境提供。')),
    ('authentication', gettext_lazy('认证'), gettext_lazy('选择认证方式'),
     gettext_lazy('选择员工登录及找回密码时可以使用的方式。')),
    ('administrator', gettext_lazy('管理员'), gettext_lazy('指定首个管理员'),
     gettext_lazy('填写本地管理员账号。预检通过后再设置密码。')),
    ('preflight', gettext_lazy('预检'), gettext_lazy('预检与初始化'),
     gettext_lazy('预检通过后，备份配置并创建首个管理员。')),
)


class FinishForm(forms.Form):
    password = forms.CharField(
        label=gettext_lazy('管理员密码'), min_length=12, max_length=1024, strip=False,
        widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}),
        help_text=gettext_lazy('至少 12 个字符。'),
    )
    password_confirm = forms.CharField(
        label=gettext_lazy('确认管理员密码'), max_length=1024, strip=False,
        widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}),
    )

    def clean(self):
        data = super().clean()
        if 'password' in data and 'password_confirm' in data and data['password'] != data['password_confirm']:
            self.add_error('password_confirm', _('两次输入的密码不一致。'))
        return data


def failure(
    request, *, status, title=gettext_lazy('无法继续'),
    message=gettext_lazy('请在本机重新打开安装向导。'), activation_help=False,
):
    return render(request, 'setup/error.html', {
        'title': title, 'message': message, 'activation_help': activation_help,
    }, status=status)


def bad_request(request, exception):
    return failure(request, status=400)


def not_found(request, exception):
    return failure(request, status=404, title=_('页面不存在'))


def unavailable(request):
    return failure(request, status=500, message=_('安装向导暂时无法处理请求。请检查本机进程后重试。'))


def csrf_failure(request, reason=''):
    return failure(request, status=403, title=_('请求已失效'), message=_('请从当前浏览器重新打开向导，再提交表单。'))


@require_GET
def stylesheet(request):
    shared = (SHARED_ASSETS / 'css/ui-components.css').read_bytes()
    return HttpResponse(shared + b'\n' + (ASSETS / 'setup.css').read_bytes(), content_type='text/css; charset=utf-8')


@require_GET
def javascript(request):
    shared = (SHARED_ASSETS / 'js/ui-components.js').read_bytes()
    return HttpResponse(shared + b'\n' + (ASSETS / 'setup.js').read_bytes(), content_type='text/javascript; charset=utf-8')


def _unlock_page(request, *, error='', status=200, wait=0):
    response = render(request, 'setup/unlock.html', {'error': error}, status=status)
    if wait:
        response['Retry-After'] = str(wait)
    return response


def _deployment_summary(environ):
    database = environ.get('SSPP_DB_ENGINE', '').strip().lower() or 'sqlite'
    credentials = [
        ('DJANGO_SECRET_KEY', _('Django 签名密钥')), ('LDAP_LOGIN_USER', _('目录服务账号')),
        ('LDAP_LOGIN_PASSWORD', _('目录服务密码')),
    ]
    if database == 'postgresql':
        credentials.extend([('SSPP_DB_USER', _('数据库账号')), ('SSPP_DB_PASSWORD', _('数据库密码'))])
    return {
        'database': {'sqlite': 'SQLite', 'postgresql': 'PostgreSQL'}.get(database, _('配置无效')),
        'cache': 'Redis' if environ.get('REDIS_URL', '').strip() else _('单实例内存'),
        'credentials': [
            {'name': name, 'present': bool(environ.get(key, '').strip())}
            for key, name in credentials
        ],
    }


def _review_summary(values):
    from .wizard import STEP_FORMS
    from utils.ldap.factory import LDAPFactory

    authentication = values.get('authentication', {})
    directory_name = values.get('directory', {}).get('ldap_type')
    directory_type = LDAPFactory.adapter_type(directory_name)
    fields = STEP_FORMS['authentication'].base_fields

    def labels(name):
        choices = dict(fields[name].choices) if name in fields else {}
        return [str(choices[value]) for value in authentication.get(name, []) if value in choices]

    sign_in = [_('目录账号')] if authentication.get('directory_login') else []
    sign_in.extend(labels('providers'))
    return {
        'site': values.get('site', {}).get('home_url', ''),
        'directory': _(str(directory_type.label or directory_name)) if directory_type else '',
        'sign_in': _('、').join(sign_in),
        'reset': ' + '.join(labels('recovery_reset')) or _('未设置在线验证'),
        'unlock': ' + '.join(labels('recovery_unlock')) or _('未设置在线验证'),
        'administrator': values.get('administrator', {}).get('username', ''),
    }


def _localized_check(item):
    # Translate saved preflight results at display time, including after a language change.
    params = {
        key: _('、').join(value) if isinstance(value, list) else value
        for key, value in item.get('params', {}).items()
    }
    message = _(item['message'])
    return {'name': _(item['name']), 'ok': item['ok'], 'message': message % params if params else message}


def _page(request, index, *, form=None, finish=None, error='', status=200):
    identifier, _, title, description = STEPS[index]
    values = request.session.get(VALUES, {})
    preflight = request.session.get(PREFLIGHT)
    if form is None and identifier != 'preflight':
        from .wizard import STEP_FORMS

        form = STEP_FORMS[identifier](initial=values.get(identifier, {}))
    return render(request, 'setup/wizard.html', {
        'stage': identifier, 'title': title, 'description': description,
        'progress': [
            {'label': label, 'current': number == index, 'complete': number < index}
            for number, (_, label, _, _) in enumerate(STEPS)
        ],
        'has_previous': index > 0, 'form': form, 'finish': finish if finish is not None else FinishForm(),
        'checks': [_localized_check(item) for item in preflight['checks']] if preflight else [],
        'ready': bool(preflight and preflight['digest']),
        'deployment': _deployment_summary(settings.SETUP_STATE.environ) if identifier == 'site' else None,
        'review': _review_summary(values) if identifier == 'preflight' else None,
        'error': error,
    }, status=status)


def _check(request, index, state):
    from .wizard import WizardError, build_config, preflight

    request.session.pop(PREFLIGHT, None)
    try:
        config_yaml = build_config(request.session[VALUES], state.environ)
        checks = preflight(config_yaml, state.environ)
        ready = bool(checks) and all(item.get('ok') is True for item in checks)
    except WizardError as error:
        return _page(request, index, error=error.localized_message(), status=422)
    except Exception:
        return _page(request, index, error=_('预检无法完成，请核对部署环境中的配置和凭据。'), status=422)
    request.session[PREFLIGHT] = {
        'checks': [{
            'name': item['name'], 'ok': item['ok'] is True,
            'message': item.get('message_id', item['message']), 'params': item.get('message_params', {}),
        } for item in checks],
        'digest': sha256(config_yaml.encode()).hexdigest() if ready else '',
    }
    return redirect('setup_wizard')


def _download(config_yaml):
    return HttpResponse(config_yaml, content_type='application/yaml; charset=utf-8',
                        headers={'Content-Disposition': 'attachment; filename="config.yaml"'})


@sensitive_variables('activation_code')
def _complete(request, config_yaml, administrator, activation_code):
    # The server exits after this response. The page carries its own style and download.
    stylesheet = (ASSETS / 'setup.css').read_text(encoding='utf-8')
    response = render(request, 'setup/complete.html', {
        'stylesheet': stylesheet,
        'config_base64': b64encode(config_yaml.encode()).decode('ascii'),
        'administrator': administrator,
        'activation_code': activation_code,
    })
    response.setup_style_digest = b64encode(sha256(stylesheet.encode()).digest()).decode('ascii')
    return response


@sensitive_variables('form', 'activation_code')
def _apply(request, index, state, *, backup):
    from .bootstrap import BootstrapError, run_bootstrap
    from .wizard import build_config

    check = request.session.get(PREFLIGHT, {})
    if not check.get('digest'):
        return _page(request, index, error=_('请先通过预检。'), status=409)
    values = request.session[VALUES]
    try:
        config_yaml = build_config(values, state.environ)
    except Exception:
        return _page(request, index, error=_('无法生成配置，请重新预检。'), status=422)
    if sha256(config_yaml.encode()).hexdigest() != check['digest']:
        request.session.pop(PREFLIGHT, None)
        return _page(request, index, error=_('配置已有变化，请重新预检。'), status=409)
    if backup:
        return _download(config_yaml)
    form = FinishForm(request.POST)
    if not form.is_valid():
        return _page(request, index, finish=form, status=422)
    if not state.begin_finish(request.session.get(AUTHORIZATION)):
        return _page(request, index, error=_('当前请求已失效，或正在初始化。'), status=409)
    stop = False
    try:
        administrator = values['administrator']['username']
        activation_code = run_bootstrap(config_yaml, administrator, form.cleaned_data['password'], state.environ)
        stop = True
        request.session.flush()
        return _complete(request, config_yaml, administrator, activation_code)
    except BootstrapError as error:
        stop = error.code in {'ALREADY_INITIALIZED', 'UNKNOWN_RESULT'}
        if stop:
            request.session.flush()
            return failure(
                request, status=409, title=_('初始化已停止'), message=_(str(error)),
                activation_help=error.code == 'UNKNOWN_RESULT',
            )
        return _page(request, index, error=_(str(error)), status=422)
    except Exception:
        stop = True
        request.session.flush()
        return failure(
            request, status=500, title=_('初始化已停止'), message=_('初始化结果无法确认。请先核对管理数据库。'),
            activation_help=True,
        )
    finally:
        state.end_finish(stop=stop)


@sensitive_post_parameters('token', 'password', 'password_confirm')
@require_http_methods(['GET', 'POST'])
def wizard(request):
    state = settings.SETUP_STATE
    if state.finished or state.remaining <= 0:
        return failure(request, status=410, title=_('安装会话已结束'))
    action = request.POST.get('action') if request.method == 'POST' else None
    if action == 'authorize':
        authorization, wait = state.authorize(request.POST.get('token', '').strip())
        if not authorization:
            message = _('尝试次数过多，请稍后再试。') if wait else _('令牌不正确、已过期或已使用。')
            return _unlock_page(request, error=message, status=429 if wait else 403, wait=wait)
        request.session.flush()
        request.session[AUTHORIZATION] = authorization
        request.session.set_expiry(max(1, int(state.remaining)))
        return redirect('setup_wizard')
    if not state.authorized(request.session.get(AUTHORIZATION)):
        return _unlock_page(request, status=403 if request.method == 'POST' else 200)

    index = request.session.get(STAGE, 0)
    step = STEPS[index][0]
    if request.method == 'GET':
        return _page(request, index)
    if request.POST.get('step') != step:
        return _page(request, index, error=_('安装进度已有变化，请在当前步骤继续。'), status=409)
    if action == 'back' and index:
        request.session[STAGE] = index - 1
        request.session.pop(PREFLIGHT, None)
        return redirect('setup_wizard')
    if step == 'preflight':
        if action == 'preflight':
            return _check(request, index, state)
        if action in {'backup', 'finish'}:
            return _apply(request, index, state, backup=action == 'backup')
    elif action == 'continue':
        from .wizard import STEP_FORMS

        form = STEP_FORMS[step](request.POST)
        if not form.is_valid():
            return _page(request, index, form=form, status=422)
        request.session[VALUES] = {**request.session.get(VALUES, {}), step: form.cleaned_data}
        request.session[STAGE] = index + 1
        return redirect('setup_wizard')
    return _page(request, index, error=_('无法识别此表单操作。'), status=400)
