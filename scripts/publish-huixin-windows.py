#!/usr/bin/env python3
"""Promote a verified Huixin Windows NSIS installer to the desktop update feed."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.request import urlopen

from huixin_release import (
    PIPELINE, PREFIX, PUBLIC, SOURCE, VERSION, find_releases, gh_api, hash_stream,
    oss_client, stage_asset, upload_verified, version_key,
)

ASSETS = Path("huixin-windows-assets")
LATEST = f"{PREFIX}/latest/latest.yml"
SITE = "https://huixin.ottermind.cn/studio/desktop-downloads/latest/latest.yml"
REQUIRED_STEPS = {
    "Verify production payload",
    "Sign installer and seal it for transport",
    "Verify Authenticode, publisher and timestamp",
    "Retain only the verified installer in the private draft",
}


def check_build(version, run_id, *, automatic_attempt=None):
    if not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError("Invalid Windows build ID")
    path = f"repos/{PIPELINE}/actions/runs/{run_id}"
    run = gh_api(path)
    title = re.fullmatch(
        rf"Huixin Production Windows v({VERSION.pattern}) @ ([0-9a-f]{{40}})(?: \[(auto-publish|build-only)\])?",
        run["display_title"],
    )
    if (
        not title or run["path"] != ".github/workflows/huixin-production-windows.yml"
        or run["head_branch"] != "main" or run["event"] != "workflow_dispatch"
        or run["conclusion"] != "success"
    ):
        raise ValueError("Expected a successful production Windows build for this version")
    if automatic_attempt is not None:
        if title[3] != "auto-publish" or str(run["run_attempt"]) != automatic_attempt:
            raise ValueError("Build is not marked for this automatic publication attempt")
    elif title[1] != version:
        raise ValueError("Requested version does not match the Windows build")
    version = title[1]
    jobs = gh_api(f"{path}/attempts/{run['run_attempt']}/jobs")["jobs"]
    passed = {
        step["name"] for job in jobs if job["conclusion"] == "success"
        for step in job["steps"] if step["conclusion"] == "success"
    }
    if not REQUIRED_STEPS <= passed:
        raise ValueError("Missing Windows package or signing checks")
    return f"huixin-production-windows-v{version}-{run_id}-{run['run_attempt']}", title[2], version


def installer(version):
    return ASSETS / f"huixin_ottermind-{version}-setup.exe"


def stage(version):
    if gh_api(f"repos/{SOURCE}")["visibility"] != "private":
        raise ValueError("Expected private source repository")
    automatic = os.environ.get("GITHUB_EVENT_NAME") == "workflow_run"
    tag, commit, version = check_build(
        version, os.environ["HUIXIN_WINDOWS_RUN"],
        automatic_attempt=os.environ["HUIXIN_BUILD_ATTEMPT"] if automatic else None,
    )
    release = find_releases({tag})[tag]
    name = f"ottermind-huixin-{version}-setup.exe"
    if release["target_commitish"] != commit or [a["name"] for a in release["assets"]] != [name]:
        raise ValueError("Unexpected draft source or installer")
    ASSETS.mkdir(exist_ok=True)
    expected = stage_asset(release, name, installer(version), "Installer")
    (ASSETS / "verified.json").write_text(json.dumps(expected))
    if automatic:
        with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as env:
            env.write(f"HUIXIN_VERSION={version}\n")
    print(f"Verified Windows build {tag} at {commit}", flush=True)


def read_site_manifest():
    with urlopen(SITE, timeout=20) as response:
        if response.headers.get("X-Huixin-Windows-Manifest") not in ("oss", "local-fallback"):
            raise ValueError("Enable the Windows OSS route on the production website first")
        return response.read(16384)


def publish(version, bucket, server_error, missing):
    requested = tuple(map(int, version.split(".")))
    current = [read_site_manifest()]
    try:
        current.append(bucket.get_object(LATEST).read(16384))
    except missing:
        pass
    if any(requested < version_key(item) for item in current):
        raise ValueError("Refusing to publish an older Windows version")

    path = installer(version)
    expected = json.loads((ASSETS / "verified.json").read_text())
    prefix = f"{PREFIX}/v{version}"
    url = f"{PUBLIC}/{prefix}/{path.name}"
    with path.open("rb") as stream:
        digest = base64.b64encode(hash_stream(stream, hashlib.sha512()).digest()).decode("ascii")
    body = (
        f"version: {version}\nfiles:\n  - url: {url}\n    sha512: {digest}\n"
        f"    size: {expected['size']}\npath: {url}\nsha512: {digest}\n"
    ).encode()
    if any(version_key(item) == requested and item != body for item in current):
        raise ValueError("Cannot change an existing Windows version")
    upload_verified(bucket, server_error, f"{prefix}/{path.name}", path, expected)
    headers = {
        "Cache-Control": "no-cache, must-revalidate",
        "Content-Type": "text/yaml; charset=utf-8",
        "x-oss-object-acl": "public-read",
    }
    bucket.put_object(f"{prefix}/latest.yml", body, headers=headers)
    bucket.put_object(LATEST, body, headers=headers)
    with urlopen(f"{PUBLIC}/{LATEST}", timeout=20) as response:
        if response.read(16384) != body or read_site_manifest() != body:
            raise RuntimeError("Windows feed switched but public verification failed")
    print(f"Published Windows {version}: {SITE}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("stage", "publish"))
    args = parser.parse_args()
    version = os.environ.get("HUIXIN_VERSION", "")
    from_build = args.action == "stage" and os.environ.get("GITHUB_EVENT_NAME") == "workflow_run"
    if not from_build and not VERSION.fullmatch(version):
        parser.error("Expected a major.minor.patch version")
    if args.action == "stage":
        stage(version)
    else:
        publish(version, *oss_client())
