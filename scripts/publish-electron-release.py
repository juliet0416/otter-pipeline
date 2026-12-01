#!/usr/bin/env python3
import base64
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

import yaml

CHANNEL_PATHS = {"production": "releases", "test": "test", "dev": "dev"}
MANIFESTS = ("latest-mac.yml", "latest.yml")
REVALIDATE = "no-cache, must-revalidate"
IMMUTABLE = "public, max-age=31536000, immutable"
CONTENT_TYPES = {
    ".dmg": "application/x-apple-diskimage",
    ".zip": "application/zip",
    ".exe": "application/x-msdownload",
    ".blockmap": "application/octet-stream",
    ".yml": "text/yaml",
}


def includes_windows(channel, mac_result, sign_result, verify_result, mac_only):
    if mac_result != "success":
        raise ValueError(f"macOS build was {mac_result}")
    if mac_only:
        return False
    if sign_result == verify_result == "success":
        return True
    if channel == "production" or sign_result == "success":
        raise ValueError(f"Windows release blocked: signing={sign_result}, verification={verify_result}")
    return False


def version_key(version, channel):
    suffix = "" if channel == "production" else f"-{channel}"
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)" + suffix, version)
    if match is None:
        raise ValueError(f"Unexpected {channel} manifest version: {version!r}")
    return tuple(map(int, match.groups()))


def load_manifest(path, version, directory, expected_names):
    manifest = yaml.safe_load(path.read_text())
    if manifest["version"] != version:
        raise ValueError(f"{path.name}: expected manifest version {version}")
    entries = manifest["files"]
    entries_by_name = {entry["url"]: entry for entry in entries}
    if len(entries) != len(expected_names) or set(entries_by_name) != set(expected_names):
        raise ValueError(f"{path.name}: unexpected installer list")
    if manifest["path"] not in entries_by_name or manifest["sha512"] != entries_by_name[manifest["path"]]["sha512"]:
        raise ValueError(f"{path.name}: primary installer does not match files")
    for name, entry in entries_by_name.items():
        artifact = directory / name
        size = artifact.stat().st_size
        with artifact.open("rb") as stream:
            digest = base64.b64encode(hashlib.file_digest(stream, "sha512").digest()).decode()
        if size <= 0 or size != entry["size"] or digest != entry["sha512"]:
            raise ValueError(f"{name}: size or SHA-512 does not match {path.name}")
    return manifest


class R2:
    def __init__(self, bucket, endpoint):
        self.bucket = bucket
        self.endpoint = endpoint

    def aws(self, *args):
        return subprocess.run(
            ["aws", *args, "--endpoint-url", self.endpoint], capture_output=True, text=True,
        )

    def read_manifest(self, key, destination):
        result = self.aws("s3api", "get-object", "--bucket", self.bucket, "--key", key, str(destination))
        if result.returncode == 0:
            return yaml.safe_load(destination.read_text())
        if "(NoSuchKey)" in result.stderr or "(404)" in result.stderr:
            return None
        raise RuntimeError(result.stderr.strip())

    def upload(self, path, key, cache_control):
        result = self.aws(
            "s3", "cp", str(path), f"s3://{self.bucket}/{key}", "--only-show-errors",
            "--content-type", CONTENT_TYPES[path.suffix], "--cache-control", cache_control,
        )
        if result.returncode:
            raise RuntimeError(result.stderr.strip())
        result = self.aws(
            "s3api", "head-object", "--bucket", self.bucket, "--key", key,
            "--query", "ContentLength", "--output", "text",
        )
        if result.returncode or int(result.stdout) != path.stat().st_size:
            raise RuntimeError(f"Could not verify {key}: {result.stderr.strip()}")


def publish(r2, assets, tag, channel, windows):
    version = tag.removeprefix("v")
    requested = version_key(version, channel)
    prefix = f"electron/{CHANNEL_PATHS[channel]}"
    product = "ottermind" if channel == "production" else f"ottermind-{channel}"
    # DMG and NSIS use channel-specific naming; ZIP names come from the product's update manifest.
    def mac_names(arch, manifest):
        zip_suffix = "-arm64-mac.zip" if arch == "arm64" else "-mac.zip"
        zip_names = [
            entry["url"] for entry in manifest["files"]
            if re.fullmatch(r"[a-zA-Z0-9._-]+", entry["url"])
            and entry["url"].endswith(f"-{version}{zip_suffix}")
        ]
        if len(zip_names) != 1:
            raise ValueError(f"Expected one ZIP for macOS {arch}")
        return (zip_names[0], f"{product}-{version}-{arch}.dmg")

    with TemporaryDirectory() as temp:
        temporary = Path(temp)
        online = {}
        pending = []
        for name in MANIFESTS:
            current = r2.read_manifest(f"{prefix}/latest/{name}", temporary / f"current-{name}")
            selected = name == MANIFESTS[0] or windows
            current_version = current["version"] if current is not None else None
            online[name] = current_version
            if not selected:
                continue
            if current_version is not None:
                current_key = version_key(current_version, channel)
                if current_key > requested:
                    raise ValueError(f"{name}: refusing to replace newer {current_version} with {version}")
                if current_key == requested:
                    continue
            if name == MANIFESTS[0]:
                mac = []
                for arch in ("arm64", "x64"):
                    path = assets / f"latest-mac-{arch}.yml"
                    manifest = yaml.safe_load(path.read_text())
                    mac.append(load_manifest(path, version, assets, mac_names(arch, manifest)))
                manifest = mac[0]
                manifest["files"] += mac[1]["files"]
            else:
                installer = f"{product}-{version}-setup.exe"
                manifest = load_manifest(assets / "windows" / name, version, assets / "windows", (installer,))
            paths = [(assets if name == MANIFESTS[0] else assets / "windows") / entry["url"]
                     for entry in manifest["files"]]
            if name == MANIFESTS[1]:
                blockmap = paths[0].with_suffix(".exe.blockmap")
                if blockmap.stat().st_size <= 0:
                    raise ValueError(f"{blockmap.name}: empty blockmap")
                paths.append(blockmap)
            path = temporary / name
            path.write_text(yaml.safe_dump(manifest, sort_keys=False))
            pending.append((path, paths))

        # Each installer is versioned, including the compatibility copies under latest/.
        # Do not replace either live manifest until all selected platform assets exist.
        for _, paths in pending:
            for path in paths:
                cache_control = REVALIDATE if path.suffix == ".blockmap" else IMMUTABLE
                r2.upload(path, f"{prefix}/{tag}/{path.name}", cache_control)
                r2.upload(path, f"{prefix}/latest/{path.name}", REVALIDATE)
        for manifest, _ in pending:
            r2.upload(manifest, f"{prefix}/{tag}/{manifest.name}", REVALIDATE)
        for manifest, _ in pending:
            r2.upload(manifest, f"{prefix}/latest/{manifest.name}", REVALIDATE)
            online[manifest.name] = version
        return online


def main():
    channel = os.environ["CHANNEL"]
    if channel not in CHANNEL_PATHS:
        raise ValueError(f"Unknown desktop channel: {channel}")
    output = Path(os.environ["GITHUB_OUTPUT"])
    if sys.argv[1] == "eligibility":
        windows = includes_windows(channel, os.environ["MAC_RESULT"], os.environ["SIGN_RESULT"],
                                   os.environ["VERIFY_RESULT"], os.environ["MAC_ONLY"] == "true")
        with output.open("a") as stream:
            print(f"windows={str(windows).lower()}", file=stream)
        return
    if sys.argv[1] != "publish":
        raise ValueError(f"Unknown release command: {sys.argv[1]}")
    r2 = R2(os.environ["R2_BUCKET_NAME"], os.environ["R2_ENDPOINT"])
    online = publish(r2, Path("assets"), os.environ["TAG"], channel, os.environ["PUBLISH_WINDOWS"] == "true")
    with output.open("a") as stream:
        print(f"mac_version={online[MANIFESTS[0]] or 'none'}", file=stream)
        print(f"windows_version={online[MANIFESTS[1]] or 'none'}", file=stream)


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, RuntimeError, TypeError, ValueError, yaml.YAMLError) as error:
        sys.exit(f"Desktop release: {error}")
