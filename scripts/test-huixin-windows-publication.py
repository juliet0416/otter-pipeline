import base64
import hashlib
import importlib.util
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import Mock, patch

import huixin_release

spec = importlib.util.spec_from_file_location("windows", Path(__file__).with_name("publish-huixin-windows.py"))
windows = importlib.util.module_from_spec(spec)
spec.loader.exec_module(windows)


class Missing(Exception):
    pass


class Conflict(Exception):
    status = 409
    code = "FileAlreadyExists"


class WindowsPublicationTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.assets = Path(self.temp.name)
        self.version = "1.0.6"
        self.content = b"signed windows installer"
        self.meta = {"size": len(self.content), "sha256": hashlib.sha256(self.content).hexdigest()}
        self.mock(windows, "ASSETS", self.assets)
        self.installer = windows.installer(self.version)
        self.installer.write_bytes(self.content)
        (self.assets / "verified.json").write_text(json.dumps(self.meta))
        self.bucket = Mock()
        self.bucket.get_object.side_effect = Missing
        self.files = {}
        self.bucket.put_object.side_effect = lambda key, data, **kw: self.files.update({key: data})
        self.verify = self.mock(huixin_release, "verify_download", Mock())
        self.site = self.mock(windows, "read_site_manifest", Mock(
            side_effect=lambda: self.files.get(windows.LATEST, b"version: 1.0.4\n")))
        self.mock(windows, "urlopen", lambda url, **kw: BytesIO(self.files[windows.LATEST]))

    def mock(self, obj, name, value):
        replacement = patch.object(obj, name, value)
        self.addCleanup(replacement.stop)
        return replacement.start()

    def publish(self):
        windows.publish(self.version, self.bucket, Conflict, Missing)

    def test_first_publication_hashes_signed_exe_and_switches_windows_last(self):
        self.verify.side_effect = lambda *_: self.assertFalse(self.files)
        self.publish()
        prefix = "electron/releases/v1.0.6"
        self.assertEqual(list(self.files), [f"{prefix}/latest.yml", "electron/releases/latest/latest.yml"])
        url = f"{windows.PUBLIC}/{prefix}/{self.installer.name}"
        self.verify.assert_called_once_with(url, self.meta)
        digest = base64.b64encode(hashlib.sha512(self.content).digest()).decode()
        self.assertEqual(self.files[windows.LATEST].decode(), (
            f"version: 1.0.6\nfiles:\n  - url: {url}\n    sha512: {digest}\n"
            f"    size: {len(self.content)}\npath: {url}\nsha512: {digest}\n"
        ))
        self.bucket.put_object_from_file.side_effect = Conflict
        self.verify.side_effect = None
        self.publish()

    def test_rejects_failed_public_download_before_switch(self):
        self.verify.side_effect = ValueError("bad bytes")
        with self.assertRaisesRegex(ValueError, "bad bytes"):
            self.publish()
        self.assertFalse(self.files)

    def test_rejects_changed_staged_exe(self):
        self.installer.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.publish()
        self.bucket.put_object_from_file.assert_not_called()

    def test_detects_rollback_even_if_site_is_stale(self):
        self.bucket.get_object.side_effect = lambda key: BytesIO(b"version: 1.0.10\n")
        with self.assertRaisesRegex(ValueError, "older"):
            self.publish()
        self.bucket.put_object_from_file.assert_not_called()

    def test_rejects_different_bytes_for_same_version(self):
        self.site.side_effect = lambda: b"version: 1.0.6\nsha512: other\n"
        with self.assertRaisesRegex(ValueError, "existing"):
            self.publish()
        self.bucket.put_object_from_file.assert_not_called()

    def test_does_not_swallow_permission_errors(self):
        self.bucket.get_object.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.publish()
        self.bucket.put_object_from_file.assert_not_called()

    def test_requires_current_build_checks(self):
        run = {
            "display_title": "Huixin Production Windows v1.0.6 @ " + "a" * 40,
            "path": ".github/workflows/huixin-production-windows.yml",
            "head_branch": "main", "event": "workflow_dispatch", "conclusion": "success", "run_attempt": 2,
        }
        checks = [{"name": name, "conclusion": "success"} for name in windows.REQUIRED_STEPS]
        jobs = {"jobs": [{"conclusion": "success", "steps": checks}]}
        with patch.object(windows, "gh_api", side_effect=[run, jobs, run, jobs]):
            tag, _ = windows.check_build(self.version, "1234")
            self.assertEqual(tag, "huixin-production-windows-v1.0.6-1234-2")
            checks.pop()
            with self.assertRaisesRegex(ValueError, "signing"):
                windows.check_build(self.version, "1234")


if __name__ == "__main__":
    main()
