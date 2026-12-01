import base64
import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

SCRIPTS = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("publication", SCRIPTS / "publish-electron-release.py")
publication = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publication)


class Bucket:
    def __init__(self, prefix="electron/releases", version="1.0.9"):
        self.objects = {
            f"{prefix}/latest/{name}": f"version: {version}\n".encode()
            for name in publication.MANIFESTS
        }
        self.fail_key = None
        self.writes = []

    def read_manifest(self, key, destination):
        return yaml.safe_load(self.objects[key]) if key in self.objects else None

    def upload(self, path, key, cache_control):
        if key == self.fail_key:
            raise RuntimeError("upload interrupted")
        self.objects[key] = path.read_bytes()
        self.writes.append(key)


class PublicationTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.assets = Path(workspace.name)
        self.version = "1.0.10"
        self.prefix = "electron/releases"
        self.bucket = Bucket()
        self.bucket.objects[f"{self.prefix}/latest/ottermind-1.0.9-setup.exe"] = b"old Windows installer"
        self.bucket.objects[f"{self.prefix}/latest/ottermind-1.0.9-arm64.dmg"] = b"old Mac installer"
        self.previous = self.bucket.objects.copy()
        self.make_assets("production", self.version)

    def make_assets(self, channel, version):
        product = "ottermind" if channel == "production" else f"ottermind-{channel}"
        self.write_manifest(self.assets, "latest-mac-arm64.yml", version,
                            [f"{product}-{version}-arm64-mac.zip", f"{product}-{version}-arm64.dmg"])
        self.write_manifest(self.assets, "latest-mac-x64.yml", version,
                            [f"{product}-{version}-mac.zip", f"{product}-{version}-x64.dmg"])
        windows = self.assets / "windows"
        windows.mkdir(exist_ok=True)
        exe = f"{product}-{version}-setup.exe"
        self.write_manifest(windows, "latest.yml", version, [exe])
        (windows / (exe + ".blockmap")).write_bytes(b"blockmap")

    def write_manifest(self, folder, name, version, names):
        entries = []
        for artifact in names:
            payload = artifact.encode()
            (folder / artifact).write_bytes(payload)
            digest = base64.b64encode(hashlib.sha512(payload).digest()).decode()
            entries.append({"url": artifact, "sha512": digest, "size": len(payload)})
        manifest = {"version": version, "files": entries, "path": names[0], "sha512": entries[0]["sha512"]}
        (folder / name).write_text(yaml.safe_dump(manifest))

    def publish(self, windows=True):
        return publication.publish(self.bucket, self.assets, "v" + self.version, "production", windows)

    def test_production_rejects_failed_or_missing_signing_and_verification(self):
        for sign, verify in (("failure", "skipped"), ("skipped", "skipped"),
                             ("cancelled", "skipped"), ("success", "failure")):
            with self.subTest(sign=sign, verify=verify):
                with self.assertRaisesRegex(ValueError, "Windows release blocked"):
                    publication.includes_windows("production", "success", sign, verify, False)

    def test_partial_upload_keeps_both_previous_manifests_and_downloads(self):
        self.bucket.fail_key = f"{self.prefix}/latest/ottermind-{self.version}-setup.exe.blockmap"
        with self.assertRaisesRegex(RuntimeError, "upload interrupted"):
            self.publish()
        self.assertEqual({key: self.bucket.objects[key] for key in self.previous}, self.previous)
        self.bucket.fail_key = None
        self.assertEqual(set(self.publish().values()), {self.version})

    def test_integrity_failure_leaves_production_untouched(self):
        (self.assets / "windows" / f"ottermind-{self.version}-setup.exe").write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "size or SHA-512"):
            self.publish()
        self.assertEqual(self.bucket.objects, self.previous)

    def test_missing_mac_architecture_leaves_production_untouched(self):
        (self.assets / "latest-mac-x64.yml").unlink()
        with self.assertRaises(FileNotFoundError):
            self.publish()
        self.assertEqual(self.bucket.objects, self.previous)

    def test_explicit_macos_only_preserves_windows_then_allows_same_tag_completion(self):
        windows = publication.includes_windows("production", "success", "skipped", "skipped", True)
        self.assertEqual(self.publish(windows), {"latest-mac.yml": self.version, "latest.yml": "1.0.9"})
        self.assertEqual(self.bucket.objects[f"{self.prefix}/latest/latest.yml"],
                         self.previous[f"{self.prefix}/latest/latest.yml"])
        writes = len(self.bucket.writes)
        self.assertEqual(set(self.publish().values()), {self.version})
        self.assertNotIn(f"{self.prefix}/latest/latest-mac.yml", self.bucket.writes[writes:])

    def test_full_publication_retains_old_downloads_and_is_idempotent(self):
        self.assertTrue(publication.includes_windows("production", "success", "success", "success", False))
        self.assertEqual(set(self.publish().values()), {self.version})
        for key in self.previous:
            if not key.endswith(".yml"):
                self.assertEqual(self.bucket.objects[key], self.previous[key])
        for name in publication.MANIFESTS:
            manifest = yaml.safe_load(self.bucket.objects[f"{self.prefix}/latest/{name}"])
            self.assertEqual(len(manifest["files"]), 4 if name == "latest-mac.yml" else 1)
            for entry in manifest["files"]:
                for folder in ("latest", "v" + self.version):
                    payload = self.bucket.objects[f"{self.prefix}/{folder}/{entry['url']}"]
                    self.assertEqual(base64.b64encode(hashlib.sha512(payload).digest()).decode(), entry["sha512"])
        self.bucket.writes.clear()
        self.assertEqual(set(self.publish().values()), {self.version})
        self.assertEqual(self.bucket.writes, [])

    def test_older_tag_cannot_replace_newer_windows_even_if_mac_is_behind(self):
        key = f"{self.prefix}/latest/latest.yml"
        self.bucket.objects[key] = b"version: 1.1.0\n"
        with self.assertRaisesRegex(ValueError, "refusing to replace newer 1.1.0"):
            self.publish()
        self.assertEqual(self.bucket.writes, [])

    def test_test_channel_retains_existing_macos_fallback(self):
        version = "1.0.10-test"
        self.make_assets("test", version)
        bucket = Bucket("electron/test", "1.0.9-test")
        windows = publication.includes_windows("test", "success", "failure", "skipped", False)
        online = publication.publish(bucket, self.assets, "v" + version, "test", windows)
        self.assertEqual(online, {"latest-mac.yml": version, "latest.yml": "1.0.9-test"})


class SignBundleTest(unittest.TestCase):
    def test_fallback_can_extract_after_partial_download(self):
        self.download_with_fallback(b"complete bundle", True)

    def test_fallback_rejects_incorrect_checksum(self):
        self.download_with_fallback(b"incorrect bundle", False)

    def download_with_fallback(self, fallback, expected_success):
        with tempfile.TemporaryDirectory() as workspace:
            workspace = Path(workspace)
            stubs = workspace / "bin"
            stubs.mkdir()
            bundle = b"complete bundle"
            name = "win-sign-bundle-v1.0.10.tgz"
            commands = {
                "timeout": 'while [[ "$1" != curl && "$1" != gh ]]; do shift; done\nexec "$@"',
                "curl": 'while [[ "$1" != -o ]]; do shift; done\nprintf partial > "$2"\nexit 28',
                "sleep": "exit 0",
                "gh": 'while [[ "$1" != --dir ]]; do shift; done\n'
                'dest="$2/win-sign-bundle-v1.0.10.tgz"\n'
                '[[ ! -e "$dest" ]] || exit 1\ncp "$FALLBACK" "$dest"',
                "sha256sum": 'read -r expected file\nactual=$(shasum -a 256 "$file")\n[[ "${actual%% *}" == "$expected" ]]',
            }
            for command, script in commands.items():
                stub = stubs / command
                stub.write_text("#!/usr/bin/env bash\nset -eu\n" + script + "\n")
                stub.chmod(0o755)
            archive = workspace / "fallback"
            archive.write_bytes(fallback)
            result = subprocess.run(
                ["bash", str(SCRIPTS / "download-windows-sign-bundle.sh")], cwd=workspace,
                env={**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "TAG": "v1.0.10",
                     "BUNDLE_SHA256": hashlib.sha256(bundle).hexdigest(), "GITHUB_RUN_ID": "42",
                     "GITHUB_REPOSITORY": "example/pipeline", "PIPELINE_GH_TOKEN": "test", "FALLBACK": str(archive)},
                capture_output=True, text=True, check=False,
            )
            final = workspace / "bundle" / name
            self.assertEqual(result.returncode == 0, expected_success, result.stderr)
            self.assertFalse((workspace / "bundle" / (name + ".part")).exists())
            if expected_success:
                self.assertEqual(final.read_bytes(), bundle)
            else:
                self.assertFalse(final.exists())
                self.assertIn("checksum mismatch", result.stderr)


if __name__ == "__main__":
    unittest.main()
