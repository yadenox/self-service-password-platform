import {build} from 'esbuild';
import {mkdir, readdir, readFile, writeFile} from 'node:fs/promises';
import {join, relative, resolve, sep} from 'node:path';
import {fileURLToPath} from 'node:url';

const project = fileURLToPath(new URL('.', import.meta.url));
const output = resolve(project, '../static/vendor/schema-editor');
const filename = 'schema-editor.js';
const bundle = await build({
    absWorkingDir: project,
    entryPoints: ['src/main.jsx'],
    outfile: join(output, filename),
    bundle: true,
    target: 'es2022',
    format: 'iife',
    minify: true,
    define: {'process.env.NODE_ENV': '"production"'},
    legalComments: 'eof',
    write: false,
    metafile: true,
});

const packagePaths = new Set();
for (const input of Object.keys(Object.values(bundle.metafile.outputs)[0].inputs)) {
    const parts = input.split(/[\\/]/);
    const index = parts.lastIndexOf('node_modules');
    if (index < 0) continue;
    const length = parts[index + 1].startsWith('@') ? 3 : 2;
    packagePaths.add(parts.slice(0, index + length).join(sep));
}

const notices = ['Third-party notices for schema-editor.js'];
for (const path of [...packagePaths].sort()) {
    const directory = join(project, path);
    const {name, version, license} = JSON.parse(await readFile(join(directory, 'package.json'), 'utf8'));
    let files = (await readdir(directory)).filter(file => /^(licen[cs]e|notice|copying)([.-].+)?$/i.test(file))
        .sort().map(file => join(directory, file));
    if (name === '@cfworker/json-schema' && version === '4.6.0') {
        // The npm package omits the MIT license held at cfworker/cfworker@c3906dfd9dfa2477591edcbbb79dec9bc617f3c0.
        files = [join(project, 'licenses/cfworker-json-schema-4.6.0.txt'), join(directory, 'src/UNICODE-LICENSE.txt')];
    }
    if (!files.length) throw new Error(`${name}@${version} has no license file in its npm distribution`);
    notices.push(`${name}@${version} (${license})`);
    for (const file of files) {
        const text = (await readFile(file, 'utf8')).replaceAll('\r\n', '\n').trimEnd();
        notices.push(text);
    }
}

const files = {
    [filename]: Buffer.from(bundle.outputFiles[0].contents),
    'THIRD_PARTY_LICENSES.txt': Buffer.from(notices.join('\n\n') + '\n'),
};
const check = process.argv.includes('--check');
if (!check) await mkdir(output, {recursive: true});
for (const [name, contents] of Object.entries(files)) {
    const path = join(output, name);
    if (!check) {
        await writeFile(path, contents);
    } else if (!contents.equals(await readFile(path))) {
        throw new Error(`${relative(project, path)} differs from the build. Run npm run build in frontend/.`);
    }
}
