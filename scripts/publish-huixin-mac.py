#!/usr/bin/env python3
"""Promote verified Huixin Mac installers from draft releases to the dedicated OSS bucket."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.request import urlopen

from huixin_release import (
    PIPELINE, PREFIX, SOURCE, VERSION, find_releases, gh_api, hash_stream,
    oss_client, stage_asset, upload_verified, version_key,
)

LATEST = f"{PREFIX}/latest/latest-mac.yml"
SITE = "https://huixin.ottermind.cn/studio/desktop-downloads/latest/latest-mac.yml"
ASSETS = Path("huixin-mac-assets")
ARCHES = ("arm64", "x64")
REQUIRED_STEPS = {
    "Verify app and extension inside installer",
    "Notarize and staple disk image",
    "Save installer to private draft release",
}
UPDATE_ARCHIVE_STEP = "Archive the verified notarized Mac app"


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


def installer_name(version, arch):
    return f"huixin_ottermind-{version}-{arch}.dmg"


def update_name(version, arch):
    return f"huixin_ottermind-{version}-{arch}-mac.zip"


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
        verified[arch] = stage_asset(release, f"-{version}-{arch}.dmg", ASSETS / installer_name(version, arch), "Installer")
        if has_update:
            archive = update_name(version, arch)
            verified[arch]["zip"] = stage_asset(release, f"-{version}-{arch}-mac.zip", ASSETS / archive, "Update ZIP")
        print(f"Verified private release {arch}: {commit}", flush=True)
    (ASSETS / "verified.json").write_text(json.dumps(verified))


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

    publish(version, *oss_client())


if __name__ == "__main__":
    main()
