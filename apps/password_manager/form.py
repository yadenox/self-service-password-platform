# -*- coding: utf-8 -*-
from django import forms
from django.utils.translation import gettext, gettext_lazy
from django.core.exceptions import ValidationError

from utils.password_validator import get_password_validator


class NewPasswordForm(forms.Form):
    new_password = forms.CharField(
        label=gettext_lazy('新密码'),
        strip=False,
        widget=forms.PasswordInput(),
        error_messages={'required': gettext_lazy('请输入新密码。')},
    )
    confirm_password = forms.CharField(
        label=gettext_lazy('确认新密码'),
        strip=False,
        widget=forms.PasswordInput(),
        error_messages={'required': gettext_lazy('请再次输入新密码。')},
    )

    def clean_new_password(self):
        password = self.cleaned_data['new_password']
        valid, message = get_password_validator().validate(password, translate=gettext)
        if not valid:
            raise ValidationError(message, code='password_policy')
        return password

    def clean(self):
        cleaned_data = super().clean()
        if 'new_password' in cleaned_data and 'confirm_password' in cleaned_data:
            valid, message = get_password_validator().validate_confirmation(
                cleaned_data['new_password'], cleaned_data['confirm_password']
            )
            if not valid:
                self.add_error('confirm_password', ValidationError(gettext(message), code='password_mismatch'))
        return cleaned_data


class CheckForm(NewPasswordForm):
    username = forms.CharField(
        label=gettext_lazy('企业账号'),
        max_length=100,
        error_messages={
            'required': gettext_lazy('请输入企业账号。'),
            'max_length': gettext_lazy('企业账号不能超过 100 个字符。'),
        },
    )
    old_password = forms.CharField(
        label=gettext_lazy('当前密码'),
        strip=False,
        widget=forms.PasswordInput(),
        error_messages={'required': gettext_lazy('请输入当前密码。')},
    )

    def clean(self):
        cleaned_data = super().clean()
        if 'old_password' in cleaned_data and 'new_password' in cleaned_data:
            valid, message = get_password_validator().validate_not_reused(
                cleaned_data['new_password'], cleaned_data['old_password']
            )
            if not valid:
                self.add_error('new_password', ValidationError(gettext(message), code='password_same_as_old'))
        return cleaned_data
