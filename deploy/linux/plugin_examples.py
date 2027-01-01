"""Identify the configuration examples shipped with the Linux installer."""

from hashlib import sha256
from pathlib import Path

from utils.plugins import KINDS, discover


def plugin_examples():
    root = Path(__file__).resolve().parents[2]
    for kind in KINDS:
        for plugin in discover(kind):
            relative = Path('plugins') / kind / plugin.id / 'config.yaml.example'
            source = root / relative
            if not source.exists() and not source.is_symlink():
                continue
            if not source.is_file() or source.resolve() != source:
                raise ValueError(f'Invalid plugin example path: {relative.as_posix()}')
            content = source.read_bytes()
            if not content.decode('utf-8').strip() or b'\x00' in content:
                raise ValueError(f'Plugin example must contain UTF-8 text: {relative.as_posix()}')
            yield relative.as_posix(), sha256(content).hexdigest()


if __name__ == '__main__':
    for path, digest in plugin_examples():
        print(path, digest)
