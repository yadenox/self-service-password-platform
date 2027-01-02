import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from build import build


class BuildTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'source'
        self.output = self.root.parent / 'public'
        self.put('website/assets/css/site.css', 'body { color: black; }')
        self.put('website/assets/js/site.js', '/* language switch */')

    def put(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding='utf-8')
        return file

    def test_builds_only_the_page_and_referenced_assets(self):
        source = '''<!doctype html>
<link rel="stylesheet" href="assets/css/site.css?v=legacy&amp;theme=%2Bdark#style">
<script src="assets/js/site.js?mode=full#script" defer></script>
<link rel="stylesheet" href="https://example.org/site.css?v=external">
<a href="./index.html#main" data-en-href="#main">跳转</a>
<main id="main">
  <a href="../docs/guide.md#用法"
     data-en-href="../docs/en/guide.md?q=1&amp;lang=en#usage" data-en="Guide">指南</a>
  <img src="../docs/screenshot/employee.png?view=large#image" data-en-src="../docs/en/screenshot/employee.png" />
  <video src="../docs/screenshot/demo.mp4" data-en-src="../docs/en/screenshot/demo.mp4"
         poster="../docs/screenshot/employee.png" data-en-poster="../docs/en/screenshot/employee.png">
    <a href="../docs/screenshot/demo.mp4" data-en-href="../docs/en/screenshot/demo.mp4">打开视频</a>
  </video>
  <a href="../LICENSE">License</a><a href="../readme.md#start">Readme</a>
  <a href="https://example.org/docs">External docs</a>
</main>
'''
        page = self.put('website/index.html', source)
        for path in ('docs/en/guide.md', 'docs/guide.md', 'LICENSE', 'readme.md',
                     'docs/en/screenshot/employee.png', 'docs/screenshot/employee.png',
                     'docs/screenshot/demo.mp4', 'docs/en/screenshot/demo.mp4', 'docs/en/screenshot/unused.png',
                     'docs/internal/draft.md', 'website/README.md'):
            self.put(path, path)

        build(self.root, self.output, 'example/widgets', 'c0ffee')

        self.assertEqual(page.read_text(encoding='utf-8'), source)
        html = (self.output / 'index.html').read_text(encoding='utf-8')
        blob = 'https://github.com/example/widgets/blob/c0ffee/'
        css_version = sha256((self.output / 'assets/css/site.css').read_bytes()).hexdigest()[:12]
        js_version = sha256((self.output / 'assets/js/site.js').read_bytes()).hexdigest()[:12]
        for attribute in (
            'href="index.html#main"', 'data-en-href="#main"',
            f'href="assets/css/site.css?v=legacy&amp;theme=%2Bdark&amp;asset_version={css_version}#style"',
            f'src="assets/js/site.js?mode=full&amp;asset_version={js_version}#script"',
            'href="https://example.org/site.css?v=external"', f'data-en-href="{blob}docs/en/guide.md?q=1&amp;lang=en#usage"',
            f'href="{blob}docs/guide.md#用法"', f'href="{blob}LICENSE"',
            f'href="{blob}readme.md#start"', 'href="https://example.org/docs"',
            'src="docs/screenshot/employee.png?view=large#image"', 'data-en-src="docs/en/screenshot/employee.png"',
            'src="docs/screenshot/demo.mp4"', 'data-en-src="docs/en/screenshot/demo.mp4"',
            'poster="docs/screenshot/employee.png"', 'data-en-poster="docs/en/screenshot/employee.png"',
            'href="docs/screenshot/demo.mp4"', 'data-en-href="docs/en/screenshot/demo.mp4"',
            'data-en="Guide"',
        ):
            with self.subTest(attribute=attribute):
                self.assertIn(attribute, html)
        assets = {
            'assets/css/site.css': 'website/assets/css/site.css',
            'assets/js/site.js': 'website/assets/js/site.js',
            'docs/en/screenshot/employee.png': 'docs/en/screenshot/employee.png',
            'docs/screenshot/employee.png': 'docs/screenshot/employee.png',
            'docs/screenshot/demo.mp4': 'docs/screenshot/demo.mp4',
            'docs/en/screenshot/demo.mp4': 'docs/en/screenshot/demo.mp4',
        }
        copied = {file.relative_to(self.output).as_posix() for file in self.output.rglob('*') if file.is_file()}
        self.assertEqual(copied, {'index.html', *assets})
        for target, original in assets.items():
            self.assertEqual((self.output / target).read_bytes(), (self.root / original).read_bytes())

    def test_asset_versions_are_stable_and_change_only_with_their_content(self):
        self.put('website/index.html', '<link href="assets/css/site.css"><script src="assets/js/site.js"></script>')
        css = 'assets/css/site.css'
        js = 'assets/js/site.js'

        def build_page(name):
            output = self.output.parent / name
            build(self.root, output)
            return (output / 'index.html').read_text(encoding='utf-8')

        def versioned_url(asset):
            version = sha256((self.root / 'website' / asset).read_bytes()).hexdigest()[:12]
            return f'{asset}?asset_version={version}'

        first = build_page('first')
        self.assertEqual(build_page('unchanged'), first)
        self.assertIn(versioned_url(css), first)
        self.assertIn(versioned_url(js), first)

        old_css = versioned_url(css)
        self.put('website/' + css, 'body { color: white; }')
        changed_css = build_page('changed-css')
        self.assertNotEqual(versioned_url(css), old_css)
        self.assertEqual(changed_css, first.replace(old_css, versioned_url(css)))

        old_js = versioned_url(js)
        self.put('website/' + js, '/* revised language switch */')
        self.assertNotEqual(versioned_url(js), old_js)
        self.assertEqual(build_page('changed-js'), changed_css.replace(old_js, versioned_url(js)))

    def test_uses_the_default_repository_and_accepts_an_empty_directory(self):
        self.output.mkdir()
        self.put('readme.md', '# Readme')
        self.put('website/index.html', '<a href="../readme.md">Read more</a>')

        build(self.root, self.output)

        html = (self.output / 'index.html').read_text(encoding='utf-8')
        self.assertIn('https://github.com/yadenox/self-service-password-platform/blob/HEAD/readme.md', html)

    def test_rejects_existing_output_files(self):
        self.output.mkdir()
        previous = self.output / 'index.html'
        previous.write_text('previous build', encoding='utf-8')

        with self.assertRaisesRegex(ValueError, 'output directory must be empty'):
            build(self.root, self.output)

        self.assertEqual(previous.read_text(encoding='utf-8'), 'previous build')

    def test_reports_invalid_local_references_before_writing(self):
        self.put('docs/private/draft.md', '# Draft')
        for markup, message in (
            ('<a href="../docs/missing.md">Missing manual</a>', 'docs/missing.md'),
            ('<img data-en-src="../docs/en/screenshot/missing.png">', 'data-en-src=.*missing.png'),
            ('<video data-en-poster="../docs/en/screenshot/missing.png"></video>', 'data-en-poster=.*missing.png'),
            ('<a data-en-href="index.html#missing">Missing anchor</a>', 'no target for #missing'),
            ('<a href="../docs/private/draft.md">Private draft</a>', 'outside the website'),
            ('<img src="/docs/screenshot/example.png">', 'relative repository path'),
            ('<img src="file:///docs/screenshot/example.png">', 'relative repository path'),
            ('<img src="../../outside.png">', 'outside the website'),
        ):
            with self.subTest(markup=markup):
                self.put('website/index.html', markup)
                with self.assertRaisesRegex(ValueError, message):
                    build(self.root, self.output)
                self.assertFalse(self.output.exists())

    def test_does_not_follow_linked_media_out_of_the_repository(self):
        external = self.root.parent / 'external.png'
        external.touch()
        target = self.root / 'docs/screenshot/linked.png'
        target.parent.mkdir(parents=True)
        try:
            target.symlink_to(external)
        except OSError as error:
            self.skipTest(f'Cannot create a symlink on this host: {error}')
        self.put('website/index.html', '<img src="../docs/screenshot/linked.png">')

        with self.assertRaisesRegex(ValueError, 'regular file at that repository path'):
            build(self.root, self.output)

        self.assertFalse(self.output.exists())
