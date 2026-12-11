#!/usr/bin/env python3
"""Promote verified Huixin Mac installers from draft releases to the dedicated OSS bucket."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.error import HTTPError
from urllib.request import Request, urlopen

PIPELINE = "juliet0416/otter-pipeline"
SOURCE = "OtterMind/ottermind"
BUCKET = "huixi-dowload"
ENDPOINT = "https://oss-cn-beijing.aliyuncs.com"
PUBLIC = f"https://{BUCKET}.oss-cn-beijing.aliyuncs.com"
PREFIX = "electron/releases"
LATEST = f"{PREFIX}/latest/latest-mac.yml"
SITE = "https://huixin.ottermind.cn/studio/desktop-downloads/latest/latest-mac.yml"
ASSETS = Path("huixin-mac-assets")
ARCHES = ("arm64", "x64")
VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")
REQUIRED_STEPS = {
    "Verify app and extension inside installer",
    "Notarize and staple disk image",
    "Save installer to private draft release",
}
UPDATE_ARCHIVE_STEP = "Archive the verified notarized Mac app"


def gh_api(path):
    env = os.environ.copy()
    if path.startswith(f"repos/{PIPELINE}/") and env.get("PIPELINE_GH_TOKEN"):
        env["GH_TOKEN"] = env["PIPELINE_GH_TOKEN"]
    return json.loads(subprocess.check_output(["gh", "api", path], env=env))


def check_build(version, arch, run_id):
    if not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError(f"Invalid {arch} build ID")
    path = f"repos/{PIPELINE}/actions/runs/{run_id}"
    run = gh_api(path)
    title = re.fullmatch(
        rf"Huixin Production Mac v{re.escape(version)}(?: (arm64|x64))? @ ([0-9a-f]{{40}})",
        run["display_title"],
    )
    if (
        not title or (title[1] or "arm64") != arch
        or run["path"] != ".github/workflows/huixin-production-macos.yml"
        or run["head_branch"] != "main" or run["event"] != "workflow_dispatch"
        or run["conclusion"] != "success"
    ):
        raise ValueError(f"Run {run_id} is not a successful {arch} build of {version}")
    jobs = gh_api(f"{path}/attempts/{run['run_attempt']}/jobs")["jobs"]
    successful_jobs = [
        {step["name"] for step in job["steps"] if step["conclusion"] == "success"}
        for job in jobs if job["conclusion"] == "success"
    ]
    steps = next((passed for passed in successful_jobs if REQUIRED_STEPS <= passed), None)
    if steps is None:
        raise ValueError(f"Run {run_id} did not pass signature and notarization checks")
    tag = f"huixin-production-mac-v{version}"
    if title[1] is not None:
        tag += f"-{arch}"
    return f"{tag}-{run_id}-{run['run_attempt']}", title[2], UPDATE_ARCHIVE_STEP in steps


def find_releases(tags):
    releases = {}
    page_number = 1
    while releases.keys() != tags:
        page = gh_api(f"repos/{SOURCE}/releases?per_page=30&page={page_number}")
        for release in page:
            if release["tag_name"] in tags and release["draft"]:
                releases[release["tag_name"]] = release
        if len(page) < 30:
            break
        page_number += 1
    if releases.keys() != tags:
        raise ValueError("Signed private draft release is missing")
    return releases


def installer_name(version, arch):
    return f"huixin_ottermind-{version}-{arch}.dmg"


def update_name(version, arch):
    return f"huixin_ottermind-{version}-{arch}-mac.zip"


def hash_stream(stream, digest):
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest


def sha256(stream):
    return hash_stream(stream, hashlib.sha256()).hexdigest()


def matches(path, size, digest):
    with path.open("rb") as stream:
        return path.stat().st_size == size and sha256(stream) == digest


def stage(version):
    if gh_api(f"repos/{SOURCE}")["visibility"] != "private":
        raise ValueError("Expected the private source repository")
    builds = {arch: check_build(version, arch, os.environ[f"HUIXIN_{arch.upper()}_RUN"]) for arch in ARCHES}
    releases = find_releases({tag for tag, _, _ in builds.values()})
    ASSETS.mkdir(exist_ok=True)
    verified = {}
    for arch, (tag, commit, has_update) in builds.items():
        release = releases[tag]
        if release["target_commitish"] != commit:
            raise ValueError(f"Private release source mismatch for {arch}")
        verified[arch] = stage_asset(release, f"-{version}-{arch}.dmg", installer_name(version, arch), "Installer")
        if has_update:
            archive = update_name(version, arch)
            verified[arch]["zip"] = stage_asset(release, f"-{version}-{arch}-mac.zip", archive, "Update ZIP")
        print(f"Verified private release {arch}: {commit}", flush=True)
    (ASSETS / "verified.json").write_text(json.dumps(verified))


def stage_asset(release, suffix, name, label):
    [asset] = [a for a in release["assets"] if a["state"] == "uploaded" and a["name"].endswith(suffix)]
    digest = re.fullmatch(r"sha256:([0-9a-f]{64})", asset.get("digest") or "")
    if not digest or f"{label} SHA-256 `{digest[1]}`" not in release["body"]:
        raise ValueError(f"Private release digest mismatch for {name}")
    path = ASSETS / name
    with path.open("wb") as destination:
        subprocess.run(["gh", "api", "-H", "Accept: application/octet-stream",
                        f"repos/{SOURCE}/releases/assets/{asset['id']}"], stdout=destination, check=True)
    if not matches(path, asset["size"], digest[1]):
        raise ValueError(f"Downloaded {name} does not match release metadata")
    return {"size": asset["size"], "sha256": digest[1]}


def verify_download(url, expected):
    with urlopen(Request(url, headers={"Range": "bytes=0-0"}), timeout=30) as response:
        if (
            response.status != 206 or response.headers.get("Content-Range") != f"bytes 0-0/{expected['size']}"
            or len(response.read(2)) != 1
        ):
            raise ValueError(f"OSS did not serve the expected byte range: {url}")
    with urlopen(url, timeout=60) as response:
        if (
            response.status != 200 or response.headers.get("Content-Length") != str(expected["size"])
            or sha256(response) != expected["sha256"]
        ):
            raise ValueError(f"Published bytes do not match the signed installer: {url}")


def read_site_manifest():
    with urlopen(SITE, timeout=20) as response:
        if response.headers.get("X-Huixin-Mac-Manifest") not in ("oss", "local-fallback"):
            raise ValueError("The production site has not enabled the OSS Mac manifest route")
        return response.read(16384)


def read_oss_manifest(bucket, missing):
    try:
        return bucket.get_object(LATEST).read(16384)
    except missing:
        return None


def version_key(manifest):
    entry = re.search(rb"^version:\s*([0-9.]+)\s*$", manifest, re.MULTILINE)
    if entry is None or not VERSION.fullmatch(entry[1].decode("ascii")):
        raise ValueError("Invalid published Mac manifest version")
    return tuple(map(int, entry[1].split(b".")))


def upload_verified(bucket, server_error, key, path, expected):
    if not matches(path, expected["size"], expected["sha256"]):
        raise ValueError(f"Staged Mac artifact changed: {path}")
    content_type = "application/zip" if path.suffix == ".zip" else "application/x-apple-diskimage"
    url = f"{PUBLIC}/{key}"
    try:
        bucket.put_object_from_file(key, str(path), headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "Content-Type": content_type,
            "x-oss-object-acl": "public-read",
            "x-oss-forbid-overwrite": "true",
        })
    except server_error as error:
        if error.status != 409 or error.code not in ("FileAlreadyExists", "ObjectAlreadyExists"):
            raise
        try:
            verify_download(url, expected)
        except HTTPError as error:
            if error.code != 403:
                raise
            # An interrupted release may have left a private object at this version.
            existing = bucket.get_object(key)
            if existing.content_length != expected["size"] or sha256(existing) != expected["sha256"]:
                raise ValueError(f"Existing OSS object does not match the signed installer: {key}")
            bucket.put_object_acl(key, "public-read")
            verify_download(url, expected)
    else:
        verify_download(url, expected)
    return url


def publish(version, bucket, server_error, missing):
    requested = tuple(map(int, version.split(".")))
    current = [item for item in (read_site_manifest(), read_oss_manifest(bucket, missing)) if item is not None]
    if any(requested < version_key(item) for item in current):
        raise ValueError("Refusing to replace the Mac manifest with an older version")
    verified = json.loads((ASSETS / "verified.json").read_text())
    update_arches = [arch for arch in ARCHES if "zip" in verified[arch]]
    if update_arches and update_arches != list(ARCHES):
        raise ValueError("Both Mac architectures must supply a verified update ZIP")
    if not update_arches and any(b"-mac.zip" in item for item in current):
        raise ValueError("A DMG-only release cannot replace an active Mac update feed")

    version_prefix = f"{PREFIX}/v{version}"
    artifacts = [(installer_name(version, arch), verified[arch]) for arch in ARCHES]
    artifacts.extend((update_name(version, arch), verified[arch]["zip"]) for arch in update_arches)
    lines = [f"version: {version}", "files:"]
    first_update = None
    for name, expected in artifacts:
        path = ASSETS / name
        url = upload_verified(bucket, server_error, f"{version_prefix}/{name}", path, expected)
        lines.append(f"  - url: {url}")
        if update_arches:
            with path.open("rb") as stream:
                digest = base64.b64encode(hash_stream(stream, hashlib.sha512()).digest()).decode("ascii")
            lines.extend((f"    sha512: {digest}", f"    size: {expected['size']}"))
            if path.suffix == ".zip" and first_update is None:
                first_update = (url, digest)
    if first_update is not None:
        url, digest = first_update
        lines.extend((f"path: {url}", f"sha512: {digest}"))

    body = ("\n".join(lines) + "\n").encode()
    headers = {
        "Cache-Control": "no-cache, must-revalidate",
        "Content-Type": "text/yaml; charset=utf-8",
        "x-oss-object-acl": "public-read",
    }
    bucket.put_object(f"{version_prefix}/latest-mac.yml", body, headers=headers)
    bucket.put_object(LATEST, body, headers=headers)
    if read_oss_manifest(bucket, missing) != body or read_site_manifest() != body:
        raise RuntimeError("The OSS and public site manifests did not match the published content")
    print(f"Published both Mac architectures for {version}: {SITE}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("stage", "publish"))
    args = parser.parse_args()
    version = os.environ["HUIXIN_VERSION"]
    if not VERSION.fullmatch(version):
        parser.error("Expected a major.minor.patch version")
    if args.action == "stage":
        stage(version)
        return

    import oss2
    from oss2.credentials import EnvironmentVariableCredentialsProvider

    if not os.environ.get("OSS_ACCESS_KEY_ID") or not os.environ.get("OSS_ACCESS_KEY_SECRET"):
        parser.error("Missing Huixin download bucket OSS credentials")
    auth = oss2.ProviderAuthV4(EnvironmentVariableCredentialsProvider())
    bucket = oss2.Bucket(auth, ENDPOINT, BUCKET, region="cn-beijing", connect_timeout=60)
    publish(version, bucket, oss2.exceptions.ServerError, oss2.exceptions.NoSuchKey)


if __name__ == "__main__":
    main()
