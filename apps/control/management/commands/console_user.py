import getpass
import warnings

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from apps.control.directory_roles import DIRECTORY_USERNAME_PREFIX
from apps.control.forms import MAX_PASSWORD_LENGTH


class Command(BaseCommand):
    help = '创建本地控制台账号。交互输入密码。'

    def add_arguments(self, parser):
        parser.add_argument('username')

    def handle(self, *args, **options):
        if not getattr(settings, 'CONTROL_ENABLED', False):
            raise CommandError('请先启用管理控制台。')
        user_model = get_user_model()
        username = user_model.normalize_username(options['username']).strip()
        if username.casefold().startswith(DIRECTORY_USERNAME_PREFIX):
            raise CommandError('此账号名称前缀用于目录管理员身份，请使用其他名称。')
        user = user_model(**{user_model.USERNAME_FIELD: username})
        try:
            user.full_clean(exclude=['password'])
        except ValidationError as error:
            raise CommandError(' '.join(error.messages)) from None

        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            try:
                password = getpass.getpass('密码：')
                confirmation = getpass.getpass('确认密码：')
            except (getpass.GetPassWarning, EOFError):
                raise CommandError('请在可隐藏密码输入的终端执行此命令。') from None
        if password != confirmation:
            raise CommandError('两次输入的密码不一致。')
        if not password or len(password) > MAX_PASSWORD_LENGTH:
            raise CommandError(f'请输入 1 至 {MAX_PASSWORD_LENGTH} 个字符的密码。')
        try:
            validate_password(password, user=user)
        except ValidationError as error:
            raise CommandError(' '.join(error.messages)) from None
        user.set_password(password)
        try:
            with transaction.atomic():
                user.save(force_insert=True)
        except IntegrityError:
            raise CommandError('同名账号已存在。') from None
        self.stdout.write('控制台账号已创建，请分配角色。')
