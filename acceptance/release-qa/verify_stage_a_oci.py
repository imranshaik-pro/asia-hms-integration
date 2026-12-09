"""Verify two offline single-platform Stage A OCI exports without extracting files."""

import argparse
import hashlib
import json
import re
import tarfile
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{64}")
OCI = "application/vnd.oci.image."
BLOB = re.compile(r"blobs/sha256/[0-9a-f]{64}")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, "Duplicate JSON key.")
        obj[key] = value
    return obj


def verify_archive(path, *, revision, source_manifest, base, architecture):
    with tarfile.open(path, "r:*") as archive:
        files = {}
        for member in archive:
            name = member.name
            if member.isdir() and name in {"blobs", "blobs/sha256"}:
                continue
            require(member.isreg() and (
                name in {"index.json", "oci-layout"} or BLOB.fullmatch(name)
            ), "Unexpected OCI archive member.")
            require(name not in files, "Duplicate OCI archive member.")
            files[name] = member

        def read_json(name):
            member = files.get(name)
            require(member is not None and member.size <= 1024 * 1024,
                    "Missing or oversized OCI metadata.")
            with archive.extractfile(member) as stream:
                value = json.loads(stream.read(), object_pairs_hook=unique_object)
            require(isinstance(value, dict), "OCI metadata must be a JSON object.")
            return value

        verified = set()

        def verify_blob(descriptor, media_types):
            require(isinstance(descriptor, dict) and descriptor.get("mediaType") in media_types,
                    "Unexpected OCI descriptor type.")
            digest = descriptor.get("digest")
            require(isinstance(digest, str) and digest.startswith("sha256:") and SHA.fullmatch(digest[7:]),
                    "Expected a SHA-256 OCI descriptor.")
            name = "blobs/sha256/" + digest[7:]
            member = files.get(name)
            size = descriptor.get("size")
            require(member is not None and type(size) is int and member.size == size,
                    "Missing blob or descriptor size mismatch.")
            if name not in verified:
                with archive.extractfile(member) as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
                require(actual == digest[7:], "OCI blob digest mismatch.")
                verified.add(name)
            return name

        require(read_json("oci-layout").get("imageLayoutVersion") == "1.0.0", "Unsupported OCI layout.")
        index = read_json("index.json")
        manifests = index.get("manifests")
        require(index.get("schemaVersion") == 2 and isinstance(manifests, list) and len(manifests) == 1,
                "Expected one image manifest. Export provenance and SBOM separately.")
        descriptor = manifests[0]
        manifest = read_json(verify_blob(descriptor, {OCI + "manifest.v1+json"}))
        platform = descriptor.get("platform", {})
        require(platform.get("os") == "linux" and platform.get("architecture") == architecture,
                "Unexpected OCI descriptor platform.")
        require(manifest.get("schemaVersion") == 2, "Unsupported image manifest.")
        config = read_json(verify_blob(manifest.get("config"), {OCI + "config.v1+json"}))
        require(config.get("os") == "linux" and config.get("architecture") == architecture,
                "Unexpected image configuration platform.")
        labels = config.get("config", {}).get("Labels", {})
        require(all(labels.get(key) == value for key, value in {
            "org.opencontainers.image.revision": revision,
            "org.opencontainers.image.base.name": base,
            "org.asia-hms.source-manifest.sha256": source_manifest,
        }.items()), "Image labels do not match reviewed inputs.")
        layers = manifest.get("layers")
        rootfs = config.get("rootfs", {})
        diff_ids = rootfs.get("diff_ids")
        require(isinstance(layers, list) and bool(layers) and rootfs.get("type") == "layers"
                and isinstance(diff_ids, list) and len(layers) == len(diff_ids),
                "Invalid image layer inventory.")
        for layer in layers:
            verify_blob(layer, {OCI + "layer.v1.tar", OCI + "layer.v1.tar+gzip", OCI + "layer.v1.tar+zstd"})
        require(set(files) == verified | {"index.json", "oci-layout"}, "Unreferenced OCI payload.")
        return descriptor["digest"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path, nargs=2)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--source-manifest", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--architecture", choices=["amd64", "arm64"], required=True)
    args = parser.parse_args()
    try:
        require(bool(SHA.fullmatch(args.source_manifest)), "Expected a source manifest SHA-256.")
        require(bool(re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", args.base)), "Expected an immutable base digest.")
        require(not args.archives[0].samefile(args.archives[1]), "Expected two separate OCI exports.")
        first, second = (
            verify_archive(archive, revision=args.revision, source_manifest=args.source_manifest,
                           base=args.base, architecture=args.architecture)
            for archive in args.archives
        )
        require(first == second, "Rehearsal image manifests differ.")
    except (OSError, ValueError, TypeError, AttributeError, tarfile.TarError) as exc:
        parser.exit(1, f"OCI verification failed: {exc}\n")
    print(f"Matching verified linux/{args.architecture} OCI image manifest {first}")


if __name__ == "__main__":
    main()
