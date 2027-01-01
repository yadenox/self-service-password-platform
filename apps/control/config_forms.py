from types import SimpleNamespace

from django import forms
from django.utils.translation import gettext, gettext_lazy

from utils.config.config_manager import ConfigurationError
from utils.config.managed import normalize_editor_value, same_config_value
from utils.config.recovery import recovery_policy

from .config_store import SECRET_MASK
from .config_text import field_choices, field_help, field_label
from .forms import MAX_PASSWORD_LENGTH


_ACTIONS = ('save', 'preview', 'publish', 'rollback', 'discard', 'yaml', 'restart', 'publish_restart')
SETTINGS_MODES = ('form', 'yaml', 'yaml-all')
RESTART_ACTIONS = frozenset(('restart', 'publish_restart'))
CONFIRMATION_ACTIONS = frozenset(('publish', 'rollback', 'yaml')) | RESTART_ACTIONS
_RESERVED_CREDENTIAL_CODE = 'reserved_credential_mask'
_RESERVED_CREDENTIAL_ERROR = gettext_lazy('请输入实际密码或密钥。掩码为保留值。')


class ConfigActionForm(forms.Form):
    action = forms.ChoiceField(choices=[(value, value) for value in _ACTIONS])
    mode = forms.ChoiceField(choices=[(value, value) for value in SETTINGS_MODES], required=False)
    group = forms.CharField(max_length=100)
    expected_version = forms.IntegerField(min_value=0, max_value=2**63 - 1, required=False)
    draft_revision = forms.CharField(max_length=128, required=False)
    version = forms.IntegerField(min_value=0, max_value=2**63 - 1, required=False)
    password = forms.CharField(max_length=MAX_PASSWORD_LENGTH, strip=False, required=False,
                               widget=forms.PasswordInput(render_value=False))
    totp = forms.CharField(max_length=6, strip=False, required=False,
                           widget=forms.PasswordInput(render_value=False))

    def __init__(self, *args, directory=False, **kwargs):
        super().__init__(*args, **kwargs)
        del self.fields['password' if directory else 'totp']

    def clean(self):
        data = super().clean()
        action = data.get('action')
        if action != 'discard' and data.get('expected_version') is None:
            self.add_error('expected_version', gettext('缺少配置版本。'))
        if action in ('discard', 'publish', 'publish_restart') and not data.get('draft_revision'):
            self.add_error('draft_revision', gettext('请先保存配置草稿。'))
        if action == 'rollback' and data.get('version') is None:
            self.add_error('version', gettext('请选择历史版本。'))
        return data


class ManagedTextField(forms.CharField):
    def __init__(self, description, **kwargs):
        super().__init__(strip=False, **kwargs)
        self.description = description

    def to_python(self, value):
        return normalize_editor_value(self.description, super().to_python(value))


class LineListField(forms.CharField):
    def __init__(self, *, integers=False, options=(), preserve_whitespace=False, **kwargs):
        super().__init__(widget=forms.Textarea(attrs={'rows': 4}), **kwargs)
        self.integers = integers
        self.options = options
        self.preserve_whitespace = preserve_whitespace

    def prepare_value(self, value):
        if isinstance(value, (tuple, list)):
            text = '\n'.join(str(item) for item in value)
            return text + '\n' if self.preserve_whitespace and value and value[-1] == '' else text
        return super().prepare_value(value)

    def to_python(self, value):
        if value in self.empty_values:
            return []
        lines = str(value).splitlines()
        if not self.preserve_whitespace:
            lines = [line.strip() for line in lines if line.strip()]
        if self.integers:
            try:
                return [int(line) for line in lines]
            except ValueError:
                raise forms.ValidationError(gettext('每行填写一个整数。')) from None
        if self.options and any(line not in self.options for line in lines):
            raise forms.ValidationError(gettext('请填写字段列出的选项。'))
        return lines


class RecoveryPolicyField(forms.CharField):
    def __init__(self, **kwargs):
        super().__init__(widget=forms.Textarea(attrs={'rows': 4, 'spellcheck': 'false'}), **kwargs)

    def prepare_value(self, value):
        if isinstance(value, list):
            groups = [value] if all(isinstance(method, str) for method in value) else value
            return '\n'.join(' + '.join(group) for group in groups)
        return super().prepare_value(value)

    def to_python(self, value):
        if not value:
            return []
        groups = [[method.strip() for method in line.split('+')] for line in value.splitlines() if line.strip()]
        policy = SimpleNamespace(get=lambda _field, _default: groups)
        try:
            recovery_policy('reset', config=policy)
        except ConfigurationError:
            raise forms.ValidationError(gettext('请检查验证方式及组合是否重复。')) from None
        return groups


def _reject_credential_mask(value):
    if value == SECRET_MASK:
        raise forms.ValidationError(_RESERVED_CREDENTIAL_ERROR, code=_RESERVED_CREDENTIAL_CODE)


def _field(item):
    options = {'label': field_label(item), 'help_text': field_help(item), 'required': False}
    kind = item['kind']
    if item['secret']:
        options['help_text'] = options['help_text'] or gettext('保持空白以沿用现有值。')
        return forms.CharField(
            **options, max_length=item['max_length'], strip=False, validators=[_reject_credential_mask],
            widget=forms.PasswordInput(render_value=False, attrs={
                'autocomplete': 'new-password', 'placeholder': gettext('已配置') if item['configured'] else gettext('未配置'),
            }),
        )
    if kind == 'boolean':
        choices = (('True', gettext('启用')), ('False', gettext('停用')))
        if item['value'] is None:
            choices = (('', gettext('沿用现有设置')), *choices)
        return forms.TypedChoiceField(**options, choices=choices,
                                      coerce=lambda value: value == 'True')
    if kind == 'choice':
        choices = field_choices(item)
        if item['value'] is None and not any(value == '' for value, _ in choices):
            label = gettext('沿用现有标题') if item['path'].endswith('branding.title_mode') else gettext('沿用现有设置')
            choices = (('', label), *choices)
        return forms.TypedChoiceField(**options, choices=choices,
                                      coerce={str(value): value for value, _ in choices}.__getitem__)
    if kind == 'integer':
        return forms.IntegerField(**options, min_value=item['min_value'], max_value=item['max_value'])
    if kind in ('string_list', 'integer_list', 'choices'):
        codes = tuple(value for value, _ in item['choices'])
        hints = [options['help_text'], gettext('每行一项，按填写顺序保存。')]
        if codes:
            hints.append(gettext('可填写 %(choices)s。') % {'choices': gettext('、').join(codes)})
        options['help_text'] = ' '.join(filter(None, hints))
        return LineListField(**options, integers=kind == 'integer_list', options=codes,
                             preserve_whitespace=item.get('preserve_whitespace', False))
    if kind == 'json' and item.get('editor') == 'recovery_policy':
        options['help_text'] = gettext(
            '每行填写一组，同组用 + 连接。第一行写 email + totp，第二行写 passkey，即可任选一组验证。'
            '可用方式有 email（邮件）、sms（短信）、totp（动态口令）、recovery_code（恢复码）'
            '和 passkey（通行密钥）。留空关闭该操作的独立找回。'
        )
        return RecoveryPolicyField(**options)
    if kind == 'json':
        return forms.JSONField(**options, widget=forms.Textarea(attrs={'rows': 5, 'spellcheck': 'false'}))
    widget = forms.Textarea(attrs={'rows': 3}) if kind == 'textarea' else forms.TextInput
    return ManagedTextField(item, **options, max_length=item['max_length'], widget=widget)


class ManagedSettingsForm(forms.Form):
    def __init__(self, descriptions, data=None):
        super().__init__(data, prefix='config')
        self.descriptions = {item['path']: item for item in descriptions if not item['read_only']}
        for path, item in self.descriptions.items():
            self.fields[path] = _field(item)
            self.initial[path] = None if item['secret'] else item['value']

    def error_message(self):
        if any(self.has_error(path, _RESERVED_CREDENTIAL_CODE) for path in self.errors):
            return _RESERVED_CREDENTIAL_ERROR
        labels = gettext('、').join(field.label for path, field in self.fields.items() if path in self.errors)
        return gettext('请检查%(fields)s的格式。') % {'fields': labels} if labels else ''

    def changes(self):
        changes = {}
        for path, value in self.cleaned_data.items():
            name = self.add_prefix(path)
            if name not in self.data:
                continue
            if self.descriptions[path]['secret']:
                if value:
                    changes[path] = value
                continue
            initial = self.initial[path]
            field = self.fields[path]
            displayed = field.prepare_value(initial)
            received = self.data.get(name)
            if isinstance(received, str):
                displayed = '' if displayed is None else str(displayed)
                # Form submission can normalize the newline representation of a textarea.
                if received.replace('\r\n', '\n') == displayed.replace('\r\n', '\n'):
                    continue
            if isinstance(field, RecoveryPolicyField):
                initial = field.to_python(field.prepare_value(initial))
            if not same_config_value(value, initial) and not (initial is None and value in (None, '', [])):
                changes[path] = value
        return changes
