import hashlib
import io
import json
import tarfile
from unittest import TestCase

from deploy.linux.image_archive import ImageArchiveError, identity_environment


OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_CONFIG = "application/vnd.oci.image.config.v1+json"


def saved_images(*, index_target=False, mismatched_config=False):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:") as archive:
        def add(path, data):
            item = tarfile.TarInfo(path)
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))

        def digest_blob(data, media_type):
            content = json.dumps(data).encode()
            digest = hashlib.sha256(content).hexdigest()
            add("blobs/sha256/" + digest, content)
            return {"mediaType": media_type, "size": len(content), "digest": "sha256:" + digest}

        repository_refs = {}
        configs = {}
        targets = {}
        docker_manifest = []
        oci_index = []
        for role in ("APP", "PROXY"):
            classic = digest_blob({"os": "linux", "architecture": "amd64", "config": {"role": role}}, OCI_CONFIG)
            oci = classic
            if role == "APP" and mismatched_config:
                oci = digest_blob({"os": "linux", "architecture": "amd64", "config": {"role": "other"}}, OCI_CONFIG)
            platform_descriptor = digest_blob({"schemaVersion": 2, "config": oci, "layers": []}, OCI_MANIFEST)
            target = platform_descriptor
            if index_target:
                descriptor = dict(platform_descriptor, platform={"os": "linux", "architecture": "amd64"})
                target = digest_blob({"schemaVersion": 2, "manifests": [descriptor]}, OCI_INDEX)
            suffix = classic["digest"] if role == "APP" else target["digest"]
            reference = f"sspp-offline/{role.lower()}:v1.0.0-amd64-{suffix[7:]}"
            repository_refs[role] = reference
            configs[role] = classic["digest"]
            targets[role] = target["digest"]
            docker_manifest.append({"Config": "blobs/sha256/" + classic["digest"][7:], "RepoTags": [reference]})
            oci_index.append(dict(target, annotations={"io.containerd.image.name": "docker.io/" + reference}))
        add("manifest.json", json.dumps(docker_manifest).encode())
        add("index.json", json.dumps({"schemaVersion": 2, "manifests": oci_index}).encode())
    buffer.seek(0)

    expected = {}
    for role in configs:
        expected[f"{role}_CONFIG_ID"] = configs[role]
        expected[f"{role}_MANIFEST_ID"] = targets[role]
    return buffer, repository_refs, expected


class SavedImageIdentityTests(TestCase):
    def test_classic_config_and_oci_target_are_both_bound_to_the_release_tag(self):
        for index_target in (False, True):
            with self.subTest(oci_index_target=index_target):
                buffer, refs, expected = saved_images(index_target=index_target)
                with tarfile.open(fileobj=buffer) as archive:
                    output = identity_environment(archive, "amd64", refs["APP"], refs["PROXY"])

                self.assertEqual(dict(line.split("=", 1) for line in output.splitlines()), expected)
                self.assertNotEqual(expected["APP_CONFIG_ID"], expected["APP_MANIFEST_ID"])

    def test_rejects_a_different_oci_config_for_the_same_tag(self):
        buffer, refs, _ = saved_images(mismatched_config=True)
        with tarfile.open(fileobj=buffer) as archive:
            with self.assertRaisesRegex(ImageArchiveError, "configuration IDs disagree"):
                identity_environment(archive, "amd64", refs["APP"], refs["PROXY"])
