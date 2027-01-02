"""Validate Linux release artifacts using only local files and the standard library."""

import argparse
import hashlib
import posixpath
import re
import sys
import tarfile
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from deploy.linux.image_archive import identity_environment
from deploy.linux.plugin_examples import plugin_examples


ARCHIVE_NAME = re.compile(r"sspp-(v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))-linux-(amd64|arm64)(-offline)?\.tar\.gz")
MANIFEST_LINE = re.compile(r"([a-f0-9]{64})  ([A-Za-z0-9_./-]+)")
LICENSE_NAME = re.compile(r"[A-Za-z0-9-]+\.txt")
IMAGE_REFERENCE = re.compile(r"[a-z0-9][A-Za-z0-9._:/@-]+")
REQUIRED = {
    "LICENSE", "VERSION", "release.env", "SHA256SUMS", "install.sh",
    ".env.example", "conf/config.yaml.example", "conf/config.en.yaml.example", "conf/config.schema.json",
    "docs/architecture.svg", "docs/en/architecture.svg",
    "deploy/linux/sspp", "deploy/linux/compose.yaml", "deploy/linux/compose.setup.yaml",
    "deploy/linux/lib/core.sh", "deploy/linux/lib/dependencies.sh",
    "deploy/linux/lib/lifecycle.sh", "deploy/linux/lib/lifecycle_state.py",
    "deploy/linux/fetch-docker.sh", "deploy/linux/docker-dependencies.tsv",
    "deploy/linux/docker-license-sources.tsv",
    "deploy/restart/agent.py", "deploy/restart/file_agent.py",
    "deploy/teams/build_app.py", "deploy/teams/color.png", "deploy/teams/outline.png",
}
OFFLINE = {
    "images/sspp-images.tar", "images/identities.env",
    "dependencies/docker/docker.tgz", "dependencies/docker/docker-compose",
    "dependencies/docker/SHA256SUMS", "dependencies/docker/SOURCES.txt",
}
PUBLIC_GUIDES = {"readme.md", "README.zh-CN.md", "SECURITY.md", "SECURITY.en.md"} | {
    f"{directory}/{name}.md"
    for directory in ("docs", "docs/en")
    for name in (
        "README", "approvals", "audit", "branding", "cloud-sms", "console", "configuration-fields", "demo", "deployment", "directory",
        "doctor", "employee", "factors", "file-config", "global-channels", "graph-mail", "http-sms",
        "internationalization", "linux-install", "lockout",
        "managed-config",
        "monitoring", "notifications", "oidc", "platform-integration", "platform-wework", "platform-ding",
        "platform-feishu", "plugins", "providers",
        "radius", "realms", "recovery", "regional-messaging", "saml", "setup", "sms-networks", "teams-app",
        "upgrade", "workplace-approvals", "workplace-signin",
    )
}
PUBLIC_MEDIA = {
    f"{directory}/{name}"
    for directory in ("docs/screenshot", "docs/en/screenshot")
    for name in (
        "account-menu.png", "approval.png", "change-password.png", "employee-desktop.png", "employee-mobile.png",
        "feishu-center.png", "feishu-mobile.png", "feishu-redirect.png", "feishu-workbench.png",
        "home-desktop.png", "login.png", "login-mobile.png", "management.png", "realms.png",
        "recovery.png", "recovery-code.png", "recovery-demo.mp4", "recovery-factors-demo.mp4", "recovery-passkey.png",
        "recovery-totp.png", "reset-password.png", "security.png", "sms-code.png", "sms-recovery-demo.mp4",
        "sms-request.png", "sms-success.png", "unlock.png", "wecom-center.png", "wecom-redirect.png",
        "wecom-workbench.png", "workplace-demo.mp4", "workplace-mobile.png",
    )
} | {
    f"docs/en/screenshot/{provider}-{step}.png"
    for provider in ("entra", "slack")
    for step in ("workbench", "redirect", "center", "mobile")
} | {"docs/en/screenshot/global-workplace-demo.mp4"}


def read_manifest(content):
    result = {}
    for line in content.splitlines():
        match = MANIFEST_LINE.fullmatch(line)
        assert match, f"Malformed checksum record: {line!r}"
        digest, name = match.groups()
        assert name not in result, f"Duplicate checksum: {name}"
        result[name] = digest
    return result


def verify_package(path):
    match = ARCHIVE_NAME.fullmatch(path.name)
    assert match, f"Unexpected artifact name: {path.name}"
    version, arch, offline = match.groups()

    with tarfile.open(path, mode="r:gz") as archive:
        files = {}
        directories = set()
        for member in archive:
            name = member.name[2:] if member.name.startswith("./") else member.name
            if member.isdir() and name in ("", "."):
                continue
            assert all(part not in ("", ".", "..") for part in name.split("/")), name
            assert name not in files and name not in directories, f"Duplicate entry: {name}"
            if member.isdir():
                directories.add(name)
            else:
                assert member.isfile(), f"Unexpected member type: {name}"
                files[name] = member

        def read(name):
            node = archive.extractfile(files[name])
            with node:
                return node.read()

        licenses = {}
        for line in read("deploy/linux/docker-license-sources.tsv").decode().splitlines():
            if not line or line.startswith("#"):
                continue
            name, digest, _ = line.split("\t")
            assert LICENSE_NAME.fullmatch(name) and re.fullmatch(r"[a-f0-9]{64}", digest), name
            assert name not in licenses, name
            licenses[name] = digest
        assert licenses, "Missing Docker license inventory"

        examples = dict(plugin_examples())
        expected = REQUIRED | PUBLIC_GUIDES | PUBLIC_MEDIA | examples.keys()
        expected |= {f"deploy/linux/docker-licenses/{name}" for name in licenses}
        if offline:
            expected |= OFFLINE | {f"dependencies/docker/LICENSES/{name}" for name in licenses}
        assert set(files) == expected, f"Missing {expected - files.keys()}; unexpected {files.keys() - expected}"
        expected_dirs = {str(parent) for name in expected for parent in PurePosixPath(name).parents}
        assert directories <= expected_dirs, directories - expected_dirs

        manifest = read_manifest(read("SHA256SUMS").decode())
        assert set(manifest) == set(files) - {"SHA256SUMS"}, "Incomplete release checksum manifest"
        for name, member in sorted(files.items(), key=lambda pair: pair[1].offset_data):
            if name == "SHA256SUMS":
                continue
            with archive.extractfile(member) as source:
                digest = hashlib.sha256()
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(block)
                assert digest.hexdigest() == manifest[name], name

        assert read("VERSION").decode() == version + "\n"
        refs = dict(line.split("=", 1) for line in read("release.env").decode().splitlines())
        assert set(refs) == {"APP_IMAGE", "PROXY_IMAGE"}
        assert all(IMAGE_REFERENCE.fullmatch(value) for value in refs.values())
        for name, digest in licenses.items():
            assert manifest[f"deploy/linux/docker-licenses/{name}"] == digest
        for name, digest in examples.items():
            assert manifest[name] == digest, name
        for guide in PUBLIC_GUIDES:
            content = read(guide).decode()
            links = re.findall(r"\]\(([^ ()]+)\)", content)
            links += re.findall(r'<img\s+[^>]*src="([^"]+)"', content)
            for href in links:
                if href.startswith(("http:", "https:", "mailto:", "#")):
                    continue
                target = posixpath.normpath(posixpath.join(posixpath.dirname(guide), re.split(r"[?#]", href, 1)[0]))
                assert target.split("/", 1)[0] != "website", f"Source website link in {guide}: {href}"
                assert target in files, f"Broken local link in {guide}: {href}"

        if offline:
            for name, digest in licenses.items():
                assert manifest[f"dependencies/docker/LICENSES/{name}"] == digest
            pins = {
                row[0]: (row[3], row[5])
                for line in read("deploy/linux/docker-dependencies.tsv").decode().splitlines()
                if (row := line.split("\t")) and row[0] in ("amd64", "arm64")
            }
            checksums = read_manifest(read("dependencies/docker/SHA256SUMS").decode())
            assert checksums == dict(zip(("docker.tgz", "docker-compose"), pins[arch]))
            for name, digest in checksums.items():
                assert manifest[f"dependencies/docker/{name}"] == digest

            for component in ("app", "proxy"):
                prefix = f"sspp-offline/{component}:{version}-{arch}-"
                assert re.fullmatch(re.escape(prefix) + r"[a-f0-9]{64}", refs[f"{component.upper()}_IMAGE"])
            with archive.extractfile(files["images/sspp-images.tar"]) as content, tarfile.open(fileobj=content) as saved:
                expected_identities = identity_environment(saved, arch, refs["APP_IMAGE"], refs["PROXY_IMAGE"])
            assert read("images/identities.env").decode("ascii") == expected_identities, "Image identities do not match the archive"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", nargs="+", type=Path)
    for path in parser.parse_args().archives:
        verify_package(path)
        print(f"Verified {path.name}")


if __name__ == "__main__":
    main()
