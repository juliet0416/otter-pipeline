"""Shared verification and immutable OSS uploads for Huixin desktop releases."""

import hashlib
import json
import os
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
VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")


def gh_api(path):
    env = os.environ.copy()
    if path.startswith(f"repos/{PIPELINE}/") and env.get("PIPELINE_GH_TOKEN"):
        env["GH_TOKEN"] = env["PIPELINE_GH_TOKEN"]
    return json.loads(subprocess.check_output(["gh", "api", path], env=env))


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


def hash_stream(stream, digest):
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest


def sha256(stream):
    return hash_stream(stream, hashlib.sha256()).hexdigest()


def matches(path, size, digest):
    with path.open("rb") as stream:
        return path.stat().st_size == size and sha256(stream) == digest


def stage_asset(release, suffix, path, label):
    [asset] = [a for a in release["assets"] if a["state"] == "uploaded" and a["name"].endswith(suffix)]
    digest = re.fullmatch(r"sha256:([0-9a-f]{64})", asset.get("digest") or "")
    if not digest or f"{label} SHA-256 `{digest[1]}`" not in release["body"]:
        raise ValueError(f"Private release digest mismatch for {path.name}")
    with path.open("wb") as destination:
        subprocess.run(["gh", "api", "-H", "Accept: application/octet-stream",
                        f"repos/{SOURCE}/releases/assets/{asset['id']}"], stdout=destination, check=True)
    if not matches(path, asset["size"], digest[1]):
        raise ValueError(f"Downloaded {path.name} does not match release metadata")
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


def upload_verified(bucket, server_error, key, path, expected):
    if not matches(path, expected["size"], expected["sha256"]):
        raise ValueError(f"Staged Mac artifact changed: {path}")
    content_type = {
        ".zip": "application/zip",
        ".dmg": "application/x-apple-diskimage",
        ".exe": "application/octet-stream",
    }[path.suffix]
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


def version_key(manifest):
    entry = re.search(rb"^version:\s*([0-9.]+)\s*$", manifest, re.MULTILINE)
    if entry is None or not VERSION.fullmatch(entry[1].decode("ascii")):
        raise ValueError("Invalid published desktop manifest version")
    return tuple(map(int, entry[1].split(b".")))


def oss_client():
    import oss2
    from oss2.credentials import EnvironmentVariableCredentialsProvider

    if not os.environ.get("OSS_ACCESS_KEY_ID") or not os.environ.get("OSS_ACCESS_KEY_SECRET"):
        raise ValueError("Missing Huixin download bucket OSS credentials")
    auth = oss2.ProviderAuthV4(EnvironmentVariableCredentialsProvider())
    bucket = oss2.Bucket(auth, ENDPOINT, BUCKET, region="cn-beijing", connect_timeout=60)
    return bucket, oss2.exceptions.ServerError, oss2.exceptions.NoSuchKey
