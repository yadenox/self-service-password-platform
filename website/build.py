"""Build the project website from repository files using only Python's standard library."""

import argparse
import re
import shutil
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from posixpath import normpath
from urllib.parse import quote, unquote, urlsplit, urlunsplit


DEFAULT_REPOSITORY = 'yadenox/self-service-password-platform'
ASSETS = (PurePosixPath('assets/css/site.css'), PurePosixPath('assets/js/site.js'))
MEDIA_FOLDERS = {PurePosixPath('docs/screenshot'), PurePosixPath('docs/en/screenshot')}
MANUAL_FOLDERS = {PurePosixPath('docs'), PurePosixPath('docs/en')}
ROOT_DOCUMENTS = {PurePosixPath(name) for name in (
    'readme.md', 'README.zh-CN.md', 'LICENSE', 'SECURITY.en.md', 'SECURITY.md',
)}
LINK_ATTRIBUTES = {'href', 'data-en-href'}
URL_ATTRIBUTES = LINK_ATTRIBUTES | {'src', 'poster', 'data-en-src', 'data-en-poster'}


def repository_file(root, relative):
    path = root / relative
    if path.resolve() != path or not path.is_file():
        raise ValueError(f'{relative} must be a regular file at that repository path')
    return path


class Page(HTMLParser):
    def __init__(self, source, root, github_blob, asset_contents):
        super().__init__()
        self.source = source
        self.root = root
        self.github_blob = github_blob
        self.files = {asset: PurePosixPath('website') / asset for asset in ASSETS}
        self.asset_versions = {asset: sha256(contents).hexdigest()[:12] for asset, contents in asset_contents.items()}
        self.anchors = set()
        self.anchor_links = []
        self.replacements = []
        self.line_starts = [0] + [match.end() for match in re.finditer('\n', source)]

    def local_anchor(self, fragment):
        if fragment:
            self.anchor_links.append((unquote(fragment), self.getpos()[0]))

    def url(self, value, attribute):
        url = urlsplit(value)
        if url.scheme == 'file':
            raise ValueError('expected a relative repository path')
        if url.scheme or url.netloc:
            return value
        link = attribute in LINK_ATTRIBUTES
        if not url.path and link:
            self.local_anchor(url.fragment)
            return value

        path = unquote(url.path)
        if not path or path.startswith('/') or '\\' in path or any(ord(character) < 32 for character in path):
            raise ValueError('expected a relative repository path')
        relative = PurePosixPath(normpath(f'website/{path}'))
        public = relative.relative_to('website') if relative.parts[:1] == ('website',) else relative

        if link and relative == PurePosixPath('website/index.html'):
            self.local_anchor(url.fragment)
        elif relative in self.files.values() or relative.parent in MEDIA_FOLDERS and relative.suffix in {'.png', '.mp4'}:
            repository_file(self.root, relative)
            self.files[public] = relative
        elif link and (relative in ROOT_DOCUMENTS or relative.parent in MANUAL_FOLDERS and relative.suffix == '.md'):
            repository_file(self.root, relative)
            return self.github_blob + urlunsplit(('', '', quote(relative.as_posix()), url.query, url.fragment))
        else:
            raise ValueError(f'{relative} is outside the website asset and document paths')

        query = url.query
        if version := self.asset_versions.get(public):
            query = '&'.join(part for part in (query, f'asset_version={version}') if part)
        return urlunsplit(('', '', quote(public.as_posix()), query, url.fragment))

    def handle_starttag(self, tag, attrs):
        self.start_tag(tag, attrs, '>')

    def handle_startendtag(self, tag, attrs):
        self.start_tag(tag, attrs, ' />')

    def start_tag(self, tag, attrs, closing):
        line, column = self.getpos()
        changed = False
        rendered = []
        for name, value in attrs:
            if name == 'id' or tag == 'a' and name == 'name':
                self.anchors.add(value)
            if name in URL_ATTRIBUTES:
                try:
                    if value is None:
                        raise ValueError('expected a URL')
                    rewritten = self.url(value, name)
                except ValueError as error:
                    raise ValueError(f'index.html:{line} {name}={value!r}: {error}') from None
                changed |= rewritten != value
                value = rewritten
            rendered.append(f' {name}' if value is None else f' {name}="{escape(value, quote=True)}"')

        if changed:
            begin = self.line_starts[line - 1] + column
            end = begin + len(self.get_starttag_text())
            self.replacements.append((begin, end, f'<{tag}{"".join(rendered)}{closing}'))

    def render(self):
        self.feed(self.source)
        self.close()
        for anchor, line in self.anchor_links:
            if anchor not in self.anchors:
                raise ValueError(f'index.html:{line} has no target for #{anchor}')
        output = self.source
        for begin, end, replacement in reversed(self.replacements):
            output = output[:begin] + replacement + output[end:]
        return output


def build(root, output, repository=DEFAULT_REPOSITORY, ref='HEAD'):
    if not re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+', repository) or repository.split('/')[-1] in {'.', '..'}:
        raise ValueError('repository must be in owner/repo format')
    if not ref or ref in {'.', '..'}:
        raise ValueError('ref must name a Git commit or ref')
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError(f'output directory must be empty: {output}')

    root = root.resolve()
    blob = f'https://github.com/{repository}/blob/{quote(ref, safe="")}/'
    source = repository_file(root, PurePosixPath('website/index.html')).read_text(encoding='utf-8')
    asset_contents = {asset: repository_file(root, PurePosixPath('website') / asset).read_bytes() for asset in ASSETS}
    page = Page(source, root, blob, asset_contents)
    rendered = page.render()
    files = {target: repository_file(root, relative) for target, relative in page.files.items()}

    output.mkdir(parents=True, exist_ok=True)
    for target, source_file in files.items():
        destination = output / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        if target in asset_contents:
            destination.write_bytes(asset_contents[target])
        else:
            shutil.copyfile(source_file, destination)
    (output / 'index.html').write_bytes(rendered.encode('utf-8'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='empty or new directory for the built site')
    parser.add_argument('--repository', default=DEFAULT_REPOSITORY, help='GitHub repository in owner/repo format')
    parser.add_argument('--ref', default='HEAD', help='Git commit or ref for documentation links')
    args = parser.parse_args()
    try:
        build(Path(__file__).resolve().parents[1], args.output, args.repository, args.ref)
    except (OSError, ValueError) as error:
        parser.exit(1, f'Website build failed. {error}\n')


if __name__ == '__main__':
    main()
