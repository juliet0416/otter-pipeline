import hashlib
import importlib.util
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import Mock, patch
from urllib.error import HTTPError

spec = importlib.util.spec_from_file_location("publisher", Path(__file__).with_name("publish-huixin-mac.py"))
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)


class NoSuchKey(Exception):
    pass


class AlreadyExists(Exception):
    status = 409
    code = "FileAlreadyExists"


class PublicationTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        assets = Path(temp.name)
        asset_path = patch.object(publisher, "ASSETS", assets)
        asset_path.start()
        self.addCleanup(asset_path.stop)
        self.version = "1.0.1"
        self.prefix = f"{publisher.PREFIX}/v{self.version}"
        self.keys = []
        verified = {}
        for arch in publisher.ARCHES:
            name = publisher.installer_name(self.version, arch)
            content = arch.encode()
            (assets / name).write_bytes(content)
            self.keys.append(f"{self.prefix}/{name}")
            verified[arch] = {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        (assets / "verified.json").write_text(json.dumps(verified))
        self.body = (
            "version: 1.0.1\nfiles:\n" +
            "".join(f"  - url: {publisher.PUBLIC}/{key}\n" for key in self.keys)
        ).encode()
        self.bucket = Mock()

    def test_verify_both_installers_before_promoting_latest(self):
        events = []
        self.bucket.put_object_from_file.side_effect = lambda key, *args, **kwargs: events.append(key)
        self.bucket.put_object.side_effect = lambda key, *args, **kwargs: events.append(key)
        with patch.object(publisher, "read_site_manifest", side_effect=[b"version: 1.0.0\n", self.body]), \
             patch.object(publisher, "read_oss_manifest", side_effect=[None, self.body]), \
             patch.object(publisher, "verify_download", side_effect=lambda url, _: events.append(url)):
            publisher.publish(self.version, self.bucket, AlreadyExists, NoSuchKey)
        expected = [event for key in self.keys for event in (key, f"{publisher.PUBLIC}/{key}")]
        self.assertEqual(events, [*expected, f"{self.prefix}/latest-mac.yml", publisher.LATEST])
        for call in self.bucket.put_object_from_file.call_args_list + self.bucket.put_object.call_args_list:
            self.assertEqual(call.kwargs["headers"]["x-oss-object-acl"], "public-read")

    def test_retry_repairs_only_a_matching_private_installer(self):
        denied = HTTPError(f"{publisher.PUBLIC}/{self.keys[0]}", 403, "Forbidden", {}, None)
        self.bucket.put_object_from_file.side_effect = [AlreadyExists, None]
        existing = BytesIO(b"arm64")
        existing.content_length = len(b"arm64")
        self.bucket.get_object.return_value = existing
        with patch.object(publisher, "read_site_manifest", side_effect=[b"version: 1.0.1\n", self.body]), \
             patch.object(publisher, "read_oss_manifest", side_effect=[None, self.body]), \
             patch.object(publisher, "verify_download", side_effect=[denied, None, None]):
            publisher.publish(self.version, self.bucket, AlreadyExists, NoSuchKey)
        self.bucket.put_object_acl.assert_called_once_with(self.keys[0], "public-read")

    def test_retry_preserves_private_acl_for_a_mismatched_installer(self):
        denied = HTTPError(f"{publisher.PUBLIC}/{self.keys[0]}", 403, "Forbidden", {}, None)
        self.bucket.put_object_from_file.side_effect = AlreadyExists
        existing = BytesIO(b"wrong")
        existing.content_length = len(b"arm64")
        self.bucket.get_object.return_value = existing
        with patch.object(publisher, "read_site_manifest", return_value=b"version: 1.0.1\n"), \
             patch.object(publisher, "read_oss_manifest", return_value=None), \
             patch.object(publisher, "verify_download", side_effect=denied):
            with self.assertRaisesRegex(ValueError, "does not match the signed installer"):
                publisher.publish(self.version, self.bucket, AlreadyExists, NoSuchKey)
        self.bucket.put_object_acl.assert_not_called()
        self.bucket.put_object.assert_not_called()

    def test_unexpected_conflict_is_not_treated_as_existing_object(self):
        error = AlreadyExists()
        error.code = "UnrelatedConflict"
        self.bucket.put_object_from_file.side_effect = error
        with patch.object(publisher, "read_site_manifest", return_value=b"version: 1.0.1\n"), \
             patch.object(publisher, "read_oss_manifest", return_value=None):
            with self.assertRaises(AlreadyExists):
                publisher.publish(self.version, self.bucket, AlreadyExists, NoSuchKey)
        self.bucket.put_object_acl.assert_not_called()

    def test_checksum_failure_keeps_latest_unchanged(self):
        self.bucket.put_object_from_file.side_effect = AlreadyExists
        with patch.object(publisher, "read_site_manifest", return_value=b"version: 1.0.0\n"), \
             patch.object(publisher, "read_oss_manifest", return_value=None), \
             patch.object(publisher, "verify_download", side_effect=ValueError("mismatched bytes")):
            with self.assertRaisesRegex(ValueError, "mismatched bytes"):
                publisher.publish(self.version, self.bucket, AlreadyExists, NoSuchKey)
        self.bucket.put_object.assert_not_called()

    def test_block_rollback_when_site_serves_fallback(self):
        with patch.object(publisher, "read_site_manifest", return_value=b"version: 1.0.0\n"), \
             patch.object(publisher, "read_oss_manifest", return_value=b"version: 1.0.2\n"):
            with self.assertRaisesRegex(ValueError, "older version"):
                publisher.publish(self.version, self.bucket, AlreadyExists, NoSuchKey)
        self.bucket.put_object_from_file.assert_not_called()

    def test_first_release_recognizes_not_found_but_not_access_denied(self):
        self.bucket.get_object.side_effect = NoSuchKey
        self.assertIsNone(publisher.read_oss_manifest(self.bucket, NoSuchKey))
        self.bucket.get_object.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            publisher.read_oss_manifest(self.bucket, NoSuchKey)


if __name__ == "__main__":
    main()
