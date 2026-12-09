"""Synthetic fixtures for the offline Stage A OCI export verifier."""

import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from verify_stage_a_oci import OCI, verify_archive


INPUTS = dict(
    revision="a" * 40,
    source_manifest="b" * 64,
    base="example.invalid/base@sha256:" + "c" * 64,
    architecture="amd64",
)


def make_archive(path, *, payload=b"layer", tampered=False, extra=False):
    files = {"oci-layout": b'{"imageLayoutVersion":"1.0.0"}'}

    def blob(content, media_type):
        raw = json.dumps(content).encode() if isinstance(content, dict) else content
        digest = hashlib.sha256(raw).hexdigest()
        files["blobs/sha256/" + digest] = raw
        return {"mediaType": OCI + media_type, "digest": "sha256:" + digest, "size": len(raw)}

    config = blob({
        "os": "linux", "architecture": INPUTS["architecture"],
        "config": {"Labels": {
            "org.opencontainers.image.revision": INPUTS["revision"],
            "org.opencontainers.image.base.name": INPUTS["base"],
            "org.asia-hms.source-manifest.sha256": INPUTS["source_manifest"],
        }},
        "rootfs": {"type": "layers", "diff_ids": ["sha256:" + hashlib.sha256(payload).hexdigest()]},
    }, "config.v1+json")
    layer = blob(payload, "layer.v1.tar")
    manifest = blob({"schemaVersion": 2, "config": config, "layers": [layer]}, "manifest.v1+json")
    manifest["platform"] = {"os": "linux", "architecture": INPUTS["architecture"]}
    files["index.json"] = json.dumps({"schemaVersion": 2, "manifests": [manifest]}).encode()
    if tampered:
        files["blobs/sha256/" + layer["digest"][7:]] = b"X" * len(payload)
    if extra:
        files["blobs/sha256/" + "0" * 64] = b"unreferenced"
    with tarfile.open(path, "w") as archive:
        for name, raw in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))


class OciVerificationTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.first = Path(workspace.name) / "first.tar"
        self.second = Path(workspace.name) / "second.tar"

    def test_replay_and_changed_layer_have_correct_manifest_digests(self):
        make_archive(self.first)
        make_archive(self.second)
        first = verify_archive(self.first, **INPUTS)
        self.assertEqual(first, verify_archive(self.second, **INPUTS))
        make_archive(self.second, payload=b"different layer")
        self.assertNotEqual(first, verify_archive(self.second, **INPUTS))

    def test_size_preserving_layer_tampering_fails(self):
        make_archive(self.first, tampered=True)
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            verify_archive(self.first, **INPUTS)

    def test_wrong_reviewed_source_fails(self):
        make_archive(self.first)
        with self.assertRaisesRegex(ValueError, "do not match"):
            verify_archive(self.first, **(INPUTS | {"source_manifest": "d" * 64}))

    def test_unreferenced_blob_fails(self):
        make_archive(self.first, extra=True)
        with self.assertRaisesRegex(ValueError, "Unreferenced"):
            verify_archive(self.first, **INPUTS)


if __name__ == "__main__":
    unittest.main()
