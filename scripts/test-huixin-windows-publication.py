import base64
import hashlib
import importlib.util
from io import BytesIO
import json
import os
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

    def build(self, marker=" [auto-publish]"):
        return {
            "display_title": f"Huixin Production Windows v{self.version} @ " + "a" * 40 + marker,
            "path": ".github/workflows/huixin-production-windows.yml",
            "head_branch": "main", "event": "workflow_dispatch", "conclusion": "success", "run_attempt": 2,
        }

    def test_automatic_publication_uses_verified_version_and_attempt(self):
        env = self.assets / "env"
        checks = [{"name": name, "conclusion": "success"} for name in windows.REQUIRED_STEPS]
        jobs = {"jobs": [{"conclusion": "success", "steps": checks}]}
        tag = "huixin-production-windows-v1.0.6-1234-2"
        draft = {"target_commitish": "a" * 40, "assets": [{"name": "ottermind-huixin-1.0.6-setup.exe"}]}
        self.mock(windows, "gh_api", Mock(side_effect=[{"visibility": "private"}, self.build(), jobs]))
        self.mock(windows, "find_releases", Mock(return_value={tag: draft}))
        self.mock(windows, "stage_asset", Mock(return_value=self.meta))
        with patch.dict(os.environ, {
            "GITHUB_EVENT_NAME": "workflow_run", "HUIXIN_WINDOWS_RUN": "1234",
            "HUIXIN_BUILD_ATTEMPT": "2", "GITHUB_ENV": str(env),
        }):
            windows.stage("")
        self.assertEqual(env.read_text(), "HUIXIN_VERSION=1.0.6\n")
        windows.find_releases.assert_called_once_with({tag})

    def test_automatic_publication_rejects_ineligible_builds(self):
        for run in [
            self.build(" [build-only]"), self.build(""), dict(self.build(), conclusion="failure"),
            dict(self.build(), event="pull_request"), dict(self.build(), head_branch="test"),
            dict(self.build(), run_attempt=3), dict(self.build(), path="another-workflow.yml"),
        ]:
            with self.subTest(run=run), patch.object(windows, "gh_api", return_value=run):
                with self.assertRaises(ValueError):
                    windows.check_build("", "1234", automatic_attempt="2")

    def test_build_only_can_still_be_promoted_manually_for_the_exact_version(self):
        checks = [{"name": name, "conclusion": "success"} for name in windows.REQUIRED_STEPS]
        jobs = {"jobs": [{"conclusion": "success", "steps": checks}]}
        run = self.build(" [build-only]")
        with patch.object(windows, "gh_api", side_effect=[run, jobs, run]):
            self.assertEqual(windows.check_build(self.version, "1234")[2], self.version)
            with self.assertRaisesRegex(ValueError, "version"):
                windows.check_build("1.0.7", "1234")

    def test_requires_current_build_checks(self):
        run = self.build("")
        checks = [{"name": name, "conclusion": "success"} for name in windows.REQUIRED_STEPS]
        jobs = {"jobs": [{"conclusion": "success", "steps": checks}]}
        with patch.object(windows, "gh_api", side_effect=[run, jobs, run, jobs]):
            tag, _, version = windows.check_build(self.version, "1234")
            self.assertEqual(version, self.version)
            self.assertEqual(tag, "huixin-production-windows-v1.0.6-1234-2")
            checks.pop()
            with self.assertRaisesRegex(ValueError, "signing"):
                windows.check_build(self.version, "1234")


if __name__ == "__main__":
    main()
