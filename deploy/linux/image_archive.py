"""Read the configuration and OCI target identities from a saved Docker image archive."""

import argparse
import hashlib
import json
import re
import sys
import tarfile
from pathlib import Path


_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
_MANIFEST_TYPES = {
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
}
_INDEX_TYPES = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}
_MAX_METADATA_SIZE = 16 * 1024 * 1024


class ImageArchiveError(ValueError):
    """The Docker and OCI metadata could not identify the same saved image."""


def _content_digest(content):
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _image_name(name):
    prefix = "docker.io/"
    return name[len(prefix):] if name.startswith(prefix) else name


def read_image_identities(archive, references, architecture):
    """Return the verified config and OCI target digests for each requested image."""
    if architecture not in ("amd64", "arm64"):
        raise ImageArchiveError("Unsupported architecture.")

    members = {}
    for member in archive.getmembers():
        name = member.name[2:] if member.name.startswith("./") else member.name
        if name in members:
            raise ImageArchiveError("Duplicate member in image archive.")
        members[name] = member

    def read(path):
        member = members.get(path)
        if member is None or not member.isfile() or member.size > _MAX_METADATA_SIZE:
            raise ImageArchiveError("Missing or invalid image metadata file.")
        with archive.extractfile(member) as source:
            return source.read()

    def blob(descriptor):
        digest = descriptor["digest"]
        if not _DIGEST.fullmatch(digest):
            raise ImageArchiveError("Invalid OCI descriptor digest.")
        content = read("blobs/sha256/" + digest[7:])
        if len(content) != descriptor["size"] or _content_digest(content) != digest:
            raise ImageArchiveError("OCI descriptor does not match its blob.")
        return content

    classic = {}
    for item in json.loads(read("manifest.json")):
        for tag in item["RepoTags"]:
            name = _image_name(tag)
            if name in classic:
                raise ImageArchiveError("Duplicate tag in Docker manifest.")
            classic[name] = item["Config"]

    index = json.loads(read("index.json"))
    if index["schemaVersion"] != 2:
        raise ImageArchiveError("Invalid OCI index version.")
    targets = {}
    for descriptor in index["manifests"]:
        annotations = descriptor.get("annotations", {})
        name = annotations.get("io.containerd.image.name") or annotations.get("org.opencontainers.image.ref.name")
        if not isinstance(name, str):
            raise ImageArchiveError("OCI archive is missing a tagged target.")
        name = _image_name(name)
        if name not in classic:
            matches = [tag for tag in classic if tag.rsplit(":", 1)[-1] == name]
            if len(matches) != 1:
                raise ImageArchiveError("OCI target does not identify a unique saved image tag.")
            name = matches[0]
        if name in targets:
            raise ImageArchiveError("Duplicate tagged target in OCI index.")
        targets[name] = descriptor

    wanted = {_image_name(ref) for ref in references}
    if set(classic) != wanted or set(targets) != wanted:
        raise ImageArchiveError("Docker and OCI archives must contain the same requested tags.")

    identities = {}
    for reference in references:
        name = _image_name(reference)
        target = targets[name]
        manifest = json.loads(blob(target))
        media_type = target["mediaType"]
        if media_type in _INDEX_TYPES and manifest["schemaVersion"] == 2:
            candidates = [
                item for item in manifest["manifests"]
                if item.get("annotations", {}).get("vnd.docker.reference.type") != "attestation-manifest"
            ]
            if len(candidates) != 1:
                raise ImageArchiveError("Expected one runnable manifest for the release platform.")
            candidate = candidates[0]
            media_type = candidate["mediaType"]
            manifest = json.loads(blob(candidate))
        if media_type not in _MANIFEST_TYPES or manifest["schemaVersion"] != 2:
            raise ImageArchiveError("Invalid OCI image manifest.")
        config = read(classic[name])
        if config != blob(manifest["config"]):
            raise ImageArchiveError("Docker and OCI image configuration IDs disagree.")
        metadata = json.loads(config)
        if (metadata["os"], metadata["architecture"]) != ("linux", architecture):
            raise ImageArchiveError("The image platform does not match the release platform.")
        config_id = _content_digest(config)
        target_id = target["digest"]
        if "sha256:" + reference.rsplit("-", 1)[-1] not in (config_id, target_id):
            raise ImageArchiveError("Offline tag does not match its image identity.")
        identities[reference] = (config_id, target_id)
    return identities


def identity_environment(archive, architecture, app, proxy):
    identities = read_image_identities(archive, (app, proxy), architecture)
    entries = []
    for role, reference in (("APP", app), ("PROXY", proxy)):
        config, target = identities[reference]
        entries.extend((f"{role}_CONFIG_ID={config}\n", f"{role}_MANIFEST_ID={target}\n"))
    return "".join(entries)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--arch", choices=("amd64", "arm64"), required=True)
    parser.add_argument("--app-image", required=True)
    parser.add_argument("--proxy-image", required=True)
    args = parser.parse_args()
    try:
        with tarfile.open(args.archive, mode="r:") as archive:
            data = identity_environment(archive, args.arch, args.app_image, args.proxy_image)
    except (AttributeError, KeyError, TypeError, OSError, tarfile.TarError, ValueError):
        print("无法从镜像归档核对配置和 OCI 清单摘要。", file=sys.stderr)
        return 1
    sys.stdout.write(data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
