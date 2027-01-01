"""Generate a field index from the bundled example only. Do not read site configuration."""

from argparse import ArgumentParser
from collections import Counter
from pathlib import Path

import yaml
from django.conf import settings
from django.utils.translation import override

from apps.control.deployment_changes import _project
from apps.control.presentation import group_label
from utils.config.managed import describe_managed_fields


def inventory(language='zh'):
    filename = 'config.en.yaml.example' if language == 'en' else 'config.yaml.example'
    sample = yaml.safe_load((Path(settings.BASE_DIR) / 'conf' / filename).read_text(encoding='utf-8'))
    schema = {item['path']: item for item in describe_managed_fields(sample)}
    _, exported, _ = _project(sample, b'example', '0' * 64)
    editable = {'.'.join(map(str, path)) for path, _ in exported.values()}

    def walk(value, prefix):
        if not isinstance(value, dict) or not value or prefix in schema:
            yield prefix
            return
        for key, child in value.items():
            yield from walk(child, f'{prefix}.{key}' if prefix else key)

    for path in sorted(set(walk(sample, '')) | schema.keys()):
        item = schema.get(path)
        if item and not item['read_only']:
            mode = '凭据输入框' if item['secret'] else '主配置 YAML'
        elif path in editable:
            mode = '部署变更单'
        else:
            mode = '部署环境'
        yield path, mode, group_label(item) if item else '—'


def render(language='zh'):
    with override('en' if language == 'en' else 'zh-hans'):
        rows = list(inventory(language))
    totals = Counter(mode for _, mode, _ in rows)
    if language == 'en':
        introduction = (
            '# Configuration field inventory\n\n'
            '[简体中文](../configuration-fields.md) · **English** · [Documentation](README.md)\n\n'
            'New deployments load `config.yaml`. In [native file mode](file-config.md), use Configuration Center '
            'forms for supported fields or the YAML editor for the full file. '
            'Supply secrets through the deployment environment and reference them in YAML. '
            'For field syntax and IDE hints, see the [bundled example](../../conf/config.en.yaml.example).\n\n'
            'The inventory combines fields set in the [bundled example](../../conf/config.en.yaml.example) with fields '
            'that Configuration Center exposes for that example. Each field counts as one entry. '
            'Commented examples, fields repeated across directory realms, and uninstalled extensions are excluded. '
            'The table omits configuration values.\n\n'
            '## Legacy maintenance options\n\n'
            'The maintenance options and group labels in the tables describe deployments that retain '
            '[database-managed configuration](managed-config.md).\n'
        )
        overview_header = '| Preferred maintenance option | Fields | Action |'
        maintenance = {
            '主配置 YAML': (
                'Main configuration YAML',
                'Save a draft in Configuration Center, review the diff, and publish.',
            ),
            '凭据输入框': (
                'Credential input',
                'Replace the credential in its module under **Update Credentials** (更新凭据). '
                'Leave the input blank to keep the current value.',
            ),
            '部署变更单': (
                'Deployment change file',
                'Open the Deployment Change Tool under Advanced Tools and load the current deployment. '
                'Download the change file for the deployment operator to merge, preflight, and apply.',
            ),
            '部署环境': (
                'Deployment environment',
                'Check the original deployment files, environment variables, and mounted files. '
                'This category includes protected fields and example placeholders that the tool cannot export as editable fields.',
            ),
        }
        details = (
            'Main configuration YAML shows explicitly configured fields. Open **Add Configuration Section** (添加配置段) '
            'to find fields that are missing. Directory connection targets must match the configured allowlist. '
            'Extensions can expose fields for editing by registering them. Before changing LDAP hosts, read '
            '[Switch LDAP servers](directory.md#switch-ldap-servers-in-the-configuration-center). '
            'See [Configuration Center](managed-config.md) for publishing and deployment.'
        )
        fields_header = '| Field | Preferred maintenance option | Configuration Center group |'
        regenerate = (
            'From the project root, run this command in an environment with the test dependencies installed.\n\n'
            '```bash\n# Regenerate this page from the bundled example and registered modules using the test settings.\n'
            'python -m tests.lab.config_inventory --lang en > docs/en/configuration-fields.md\n```'
        )
    else:
        introduction = (
            '# 配置项维护清单\n\n'
            '**简体中文** · [English](en/configuration-fields.md) · [文档首页](README.md)\n\n'
            '新部署从 `config.yaml` 加载配置。使用[原文件模式](file-config.md)时，支持的字段可通过表单维护，'
            '也可在 YAML 编辑器中维护完整文件。凭据由部署环境提供，在 YAML 中填写引用。'
            '字段写法和 IDE 提示见[随包示例](../conf/config.yaml.example)。\n\n'
            '本表合并[配置样例](../conf/config.yaml.example)中实际填写的配置项和该样例可生成的管理字段。'
            '列表按整项统计，注释示例、多组织的重复字段和未安装的扩展不计入。表中不含配置值。\n\n'
            '## 旧版维护入口\n\n'
            '表中的维护入口和分组适用于保留[数据库托管配置](managed-config.md)的部署。\n'
        )
        overview_header = '| 首选维护入口 | 项数 | 操作 |'
        maintenance = {
            '主配置 YAML': ('主配置 YAML', '在配置中心保存草稿、检查差异并发布。'),
            '凭据输入框': ('凭据输入框', '在对应模块单独替换，留空保留原值。'),
            '部署变更单': ('部署变更单', '在高级工具的部署变更工具中载入当前部署。下载变更单，由部署人员合并、预检并应用。'),
            '部署环境': ('部署环境', '核对原始部署文件、环境变量和挂载文件。受保护项及样例中无法直接导出的占位值也计入此类。'),
        }
        details = (
            '主配置 YAML 显示已明确填写的配置，在「添加配置段」中查阅缺少的参数。目录连接目标须符合显式设置的白名单，'
            '扩展按已注册的字段声明开放编辑。处理 LDAP 主机切换请先看[目录目标](directory.md#允许从配置中心切换目录服务器)。'
            '发布和部署步骤见[配置中心](managed-config.md)。'
        )
        fields_header = '| 参数 | 首选维护入口 | 配置中心分组 |'
        regenerate = (
            '在项目根目录和已安装测试依赖的环境中运行下列命令更新清单。\n\n'
            '```bash\n# 使用内置测试设置读取样例和已注册模块，重新生成本页。\n'
            'python -m tests.lab.config_inventory > docs/configuration-fields.md\n```'
        )

    print(introduction)
    print(overview_header)
    print('| --- | ---: | --- |')
    for mode, (label, note) in maintenance.items():
        print(f'| {label} | {totals[mode]} | {note} |')
    print(f'\n{details}\n')
    print(fields_header)
    print('| --- | --- | --- |')
    for path, mode, group in rows:
        print(f'| `{path}` | {maintenance[mode][0]} | {group} |')
    print(f'\n{regenerate}')


if __name__ == '__main__':
    import os
    import django

    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--lang', choices=('zh', 'en'), default='zh', help='output language (default: zh)')
    args = parser.parse_args()
    os.environ['DJANGO_SETTINGS_MODULE'] = 'tests.settings'
    django.setup()
    render(args.lang)
