"""Prepare and verify Linux installation snapshots inside the application image."""

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tarfile
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


CONFIG_FILES = {'config/.env', 'config/config.yaml'}
CERT_TREES = ('certs/https', 'certs/ldap')
SQLITE_SIDECARS = ('-wal', '-shm', '-journal')
VERSION = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,79}')
APP_UID = 10001
CONFIG_FILE_LIMIT = 16 * 1024 * 1024


class StateError(ValueError):
    pass


def path_parts(name):
    if not isinstance(name, str) or '\\' in name or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise StateError('备份路径无效。')
    parts = name.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise StateError('备份路径无效。')
    return parts


def local_path(root, name, *, directory=False, optional=False):
    current = root
    parts = path_parts(name)
    for index, part in enumerate(parts):
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            if optional:
                return None
            raise StateError('安装目录缺少备份或恢复所需的文件。') from None
        if index < len(parts) - 1 or directory:
            if not stat.S_ISDIR(info.st_mode):
                raise StateError('安装目录包含符号链接或异常目录。')
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise StateError('备份与恢复只接受未被链接的普通文件。')
    return current


def sqlite_member(database):
    if database == 'none' or re.fullmatch(r'postgresql:[a-f0-9]{64}', database):
        return None
    if database.startswith('sqlite:'):
        name = database.removeprefix('sqlite:')
        path_parts(name)
        return f'data/{name}'
    raise StateError('管理数据库位置无效。')


def sha256(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def sync_file(path):
    with path.open('rb') as file:
        os.fsync(file.fileno())


def check_sqlite(path):
    if path.stat().st_size < 100:
        raise StateError('SQLite 文件无效。')
    with closing(sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True)) as connection:
        if connection.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise StateError('SQLite 完整性校验未通过。')


def copy_sqlite(root, member, destination, scratch):
    current = local_path(root, member)
    copy = scratch / 'database.sqlite3'
    shutil.copyfile(current, copy)
    for suffix in ('-wal', '-journal'):
        if sidecar := local_path(root, member + suffix, optional=True):
            shutil.copyfile(sidecar, Path(str(copy) + suffix))
    # The isolated copy can replay a hot journal, without modifying the stopped source.
    with closing(sqlite3.connect(copy)) as source, closing(sqlite3.connect(destination)) as target:
        source.backup(target)
    check_sqlite(destination)


def certificate_files(root):
    for name in CERT_TREES:
        start = local_path(root, name, directory=True, optional=True)
        if start is None:
            continue
        for directory, subdirs, files in os.walk(start):
            for subdir in subdirs:
                local_path(root, (Path(directory) / subdir).relative_to(root).as_posix(), directory=True)
            for file in files:
                member = (Path(directory) / file).relative_to(root).as_posix()
                local_path(root, member)
                yield member


def write_tar(archive, manifest, payload):
    with tarfile.open(archive, 'w:gz') as output:
        for name in ('manifest.json', *sorted(manifest['files'])):
            source = payload / name
            info = tarfile.TarInfo(name)
            info.size = source.stat().st_size
            info.mode = 0o600
            with source.open('rb') as stream:
                output.addfile(info, stream)
    sync_file(archive)


def capture(root, work, release, database, scope):
    if not VERSION.fullmatch(release) or scope not in ('full', 'config'):
        raise StateError('备份版本或范围无效。')
    member = sqlite_member(database)
    if database.startswith('postgresql:') and scope != 'config':
        raise StateError('外部 PostgreSQL 仅支持配置备份。')
    with TemporaryDirectory(dir=work) as scratch:
        payload = Path(scratch)
        files = {}
        for name in sorted(CONFIG_FILES | set(certificate_files(root))):
            source = local_path(root, name)
            if source.stat().st_size > CONFIG_FILE_LIMIT:
                raise StateError('配置或证书文件超出大小限制。')
            target = payload / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            files[name] = sha256(target)
        if member and scope == 'full':
            target = payload / member
            target.parent.mkdir(parents=True)
            copy_sqlite(root, member, target, payload)
            files[member] = sha256(target)
        manifest = {'format': 1, 'release': release, 'database': database, 'scope': scope, 'files': files}
        (payload / 'manifest.json').write_text(json.dumps(manifest, sort_keys=True), encoding='utf-8')
        write_tar(work / 'snapshot.tar.gz', manifest, payload)


def verify_manifest(manifest):
    if (not isinstance(manifest, dict) or set(manifest) != {'format', 'release', 'database', 'scope', 'files'}
            or type(manifest['format']) is not int or manifest['format'] != 1
            or not isinstance(manifest['release'], str) or not VERSION.fullmatch(manifest['release'])
            or not isinstance(manifest['database'], str) or manifest['scope'] not in ('full', 'config')
            or not isinstance(manifest['files'], dict) or not CONFIG_FILES <= manifest['files'].keys()):
        raise StateError('备份清单无效。')
    member = sqlite_member(manifest['database'])
    if manifest['scope'] == 'config':
        member = None
    elif manifest['database'].startswith('postgresql:') or member and member not in manifest['files']:
        raise StateError('备份不包含有效的本地数据库快照。')
    for name, digest in manifest['files'].items():
        path_parts(name)
        allowed = name in CONFIG_FILES or name == member or any(name.startswith(f'{prefix}/') for prefix in CERT_TREES)
        if (not allowed
                or not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest)):
            raise StateError('备份清单包含不支持的文件或校验值。')
    return member


def check_member(info):
    if info.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or info.issparse():
        raise StateError('备份包含链接、稀疏文件或其他特殊类型。')
    path_parts(info.name)


def inspect(archive, staging):
    staging.mkdir(mode=0o700)
    with tarfile.open(archive, 'r:gz') as source:
        info = source.next()
        if info is None or info.name != 'manifest.json' or info.size > 1024 * 1024:
            raise StateError('备份清单缺失或过大。')
        check_member(info)
        manifest = json.load(source.extractfile(info))
        database = verify_manifest(manifest)
        remaining = manifest['files'].copy()
        while (info := source.next()) is not None:
            check_member(info)
            if info.name not in remaining:
                raise StateError('备份缺少清单条目或包含重复文件。')
            if info.name != database and info.size > CONFIG_FILE_LIMIT:
                raise StateError('备份中的配置或证书文件过大。')
            if info.size > shutil.disk_usage(staging).free:
                raise StateError('磁盘空间不足，无法校验备份。')
            destination = staging / info.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(info) as input_file, destination.open('xb') as output_file:
                shutil.copyfileobj(input_file, output_file)
            if sha256(destination) != remaining.pop(info.name):
                raise StateError('备份文件校验失败。')
        if remaining:
            raise StateError('备份文件不完整。')
    if database:
        check_sqlite(staging / database)
    for directory in CERT_TREES:
        (staging / directory).mkdir(parents=True, exist_ok=True)
    (staging / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    print(manifest['release'])
    print(manifest['database'])
    print(manifest['scope'])


def install_file(source, target, *, mode, uid, gid):
    shutil.copyfile(source, target)
    os.chmod(target, mode)
    os.chown(target, uid, gid)
    sync_file(target)


def apply(root, staging):
    manifest = json.loads((staging / 'manifest.json').read_text(encoding='utf-8'))
    database = verify_manifest(manifest)
    for name, expected in manifest['files'].items():
        if sha256(local_path(staging, name)) != expected:
            raise StateError('待恢复文件校验失败。')
    if database:
        check_sqlite(local_path(staging, database))
    config_dir = local_path(root, 'config', directory=True)
    cert_dir = local_path(root, 'certs', directory=True)
    for name in CONFIG_FILES:
        local_path(root, name, optional=True)
    for name in CERT_TREES:
        directory = local_path(root, name, directory=True, optional=True)
        if directory is not None and directory.is_mount():
            raise StateError('证书目录是独立挂载点，无法原子替换。')
    database_dir = None
    if database:
        database_path = root / database
        database_dir = local_path(root, database_path.parent.relative_to(root).as_posix(), directory=True)
        for suffix in ('', *SQLITE_SIDECARS):
            local_path(root, database + suffix, optional=True)

    with TemporaryDirectory(dir=config_dir) as config_temp, TemporaryDirectory(dir=cert_dir) as cert_temp:
        config_stage, cert_stage = Path(config_temp), Path(cert_temp)
        for name in CONFIG_FILES:
            filename = Path(name).name
            mode, group = (0o600, 0) if filename == '.env' else (0o640, APP_UID)
            install_file(staging / name, config_stage / filename, mode=mode, uid=0, gid=group)
        for name in CERT_TREES:
            leaf = Path(name).name
            source = staging / name
            target = cert_stage / leaf
            for directory, _, files in os.walk(source):
                path = target / Path(directory).relative_to(source)
                path.mkdir()
                os.chmod(path, 0o750)
                os.chown(path, 0, APP_UID)
                for filename in files:
                    install_file(Path(directory) / filename, path / filename, mode=0o640, uid=0, gid=APP_UID)
        if database_dir is not None:
            with TemporaryDirectory(dir=database_dir) as data_temp:
                ready = Path(data_temp) / 'database.sqlite3'
                install_file(staging / database, ready, mode=0o600, uid=APP_UID, gid=APP_UID)
                for suffix in SQLITE_SIDECARS:
                    (root / (database + suffix)).unlink(missing_ok=True)
                os.replace(ready, root / database)
        for name in CONFIG_FILES:
            os.replace(config_stage / Path(name).name, root / name)
        for name in CERT_TREES:
            leaf = Path(name).name
            if (root / name).exists():
                os.rename(root / name, cert_stage / f'previous-{leaf}')
            os.rename(cert_stage / leaf, root / name)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument('operation', choices=('capture', 'inspect', 'apply'))
    parser.add_argument('arguments', nargs='*')
    options = parser.parse_args()
    root, work = Path('/installation'), Path('/work')
    try:
        if options.operation == 'capture':
            capture(root, work, *options.arguments)
        elif options.operation == 'inspect':
            inspect(Path('/archive.tar.gz'), work / 'extracted')
        else:
            apply(root, work / 'extracted')
    except StateError as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, ValueError, tarfile.TarError, sqlite3.Error):
        print('无法处理备份文件，请核对归档、磁盘空间和安装目录权限。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
