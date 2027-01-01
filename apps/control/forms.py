from django import forms
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.hashers import check_password
from django.core.validators import MaxLengthValidator
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.debug import sensitive_variables

from utils.config.realms import realm_label, realm_names

from .permissions import ROLE_LABELS, WEB_REALM_ROLES


MAX_PASSWORD_LENGTH = 4096


class ConsoleLoginForm(forms.Form):
    username = forms.CharField(label=gettext_lazy('管理员账号'), max_length=150, widget=forms.TextInput(attrs={
        'autocomplete': 'username', 'autocapitalize': 'none', 'autofocus': True,
    }))
    password = forms.CharField(label=gettext_lazy('密码'), max_length=MAX_PASSWORD_LENGTH, strip=False, widget=forms.PasswordInput(attrs={
        'autocomplete': 'current-password',
    }))


class ConsolePasswordChangeForm(PasswordChangeForm):
    def __init__(self, user, *args, **kwargs):
        super().__init__(user, *args, **kwargs)
        for name, label in (
            ('old_password', gettext('当前控制台密码')),
            ('new_password1', gettext('新密码')),
            ('new_password2', gettext('再次输入新密码')),
        ):
            field = self.fields[name]
            field.label = label
            field.widget.attrs['maxlength'] = MAX_PASSWORD_LENGTH
            field.validators.append(MaxLengthValidator(MAX_PASSWORD_LENGTH))

    @sensitive_variables('old_password')
    def clean_old_password(self):
        old_password = self.cleaned_data['old_password']
        if not check_password(old_password, self.user.password):
            raise forms.ValidationError(self.error_messages['password_incorrect'], code='password_incorrect')
        return old_password

    @sensitive_variables()
    def clean(self):
        data = super().clean()
        if data.get('old_password') and data['old_password'] == data.get('new_password1'):
            self.add_error('new_password1', gettext('新密码需与当前密码不同。'))
        return data


class ConsoleRoleForm(forms.Form):
    username = forms.CharField(label=gettext_lazy('管理员账号'), max_length=150)
    realm = forms.ChoiceField(label=gettext_lazy('目录域'))
    role = forms.ChoiceField(label=gettext_lazy('角色'), choices=[(role, ROLE_LABELS[role]) for role in WEB_REALM_ROLES])
    action = forms.ChoiceField(label=gettext_lazy('操作'), choices=[('grant', gettext_lazy('分配')), ('revoke', gettext_lazy('撤回'))])

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['realm'].choices = [(name, realm_label(name)) for name in realm_names()]


class MockRevealForm(forms.Form):
    password = forms.CharField(max_length=MAX_PASSWORD_LENGTH, strip=False, widget=forms.PasswordInput)


class AccountDiagnosticsForm(forms.Form):
    username = forms.CharField(label=gettext_lazy('目录账号'), max_length=100, widget=forms.TextInput(attrs={
        'autocomplete': 'off', 'autocapitalize': 'none', 'spellcheck': 'false',
    }))

    def clean_username(self):
        username = self.cleaned_data['username']
        invalid = '@\\/():,=;+*?|<>[]'
        if not username.isprintable() or any(character in invalid for character in username):
            raise forms.ValidationError(gettext('请填写单个目录用户名。'))
        return username
