"""An installed package must preserve every file shipped by the bundle."""
from pathlib import Path
import os
import shutil
import tempfile
import unittest

from installer import verify_payload as payload


class PackagedPayloadTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.source = Path(self.temporary.name) / 'source'
        self.target = Path(self.temporary.name) / 'installed'
        (self.source / 'tools').mkdir(parents=True)
        (self.source / 'GUI').write_bytes(b'GUI runtime\x00')
        (self.source / 'tools/rclone').write_bytes(b'checked rclone')
        (self.source / 'empty').mkdir()
        shutil.copytree(self.source, self.target)

    def test_identical_install_with_uninstaller_passes(self):
        (self.target / 'uninstaller').write_bytes(b'installer-generated')
        self.assertEqual(payload.verify_payload(self.source, self.target), [])

    def test_same_size_corruption_is_detected(self):
        (self.target / 'GUI').write_bytes(b'bad runtime\x00')
        errors = payload.verify_payload(self.source, self.target)
        self.assertTrue(any('GUI' in error for error in errors), errors)

    def test_missing_runtime_is_detected(self):
        (self.target / 'tools/rclone').unlink()
        self.assertTrue(any('tools/rclone' in error for error in
                            payload.verify_payload(self.source, self.target)))

    def test_directory_replacing_a_file_is_detected(self):
        (self.target / 'GUI').unlink()
        (self.target / 'GUI').mkdir()
        self.assertTrue(payload.verify_payload(self.source, self.target))

    def test_empty_source_is_rejected(self):
        empty = Path(self.temporary.name) / 'empty-source'
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, 'empty'):
            payload.verify_payload(empty, self.target)

    @unittest.skipIf(os.name == 'nt', 'POSIX executable permissions')
    def test_executable_bit_is_preserved(self):
        (self.source / 'tools/rclone').chmod(0o755)
        (self.target / 'tools/rclone').chmod(0o644)
        self.assertTrue(payload.verify_payload(self.source, self.target))

    @unittest.skipIf(os.name == 'nt', 'POSIX bundle symlinks')
    def test_symlinks_must_retain_their_target(self):
        (self.source / 'link').symlink_to('GUI')
        (self.target / 'link').symlink_to('tools/rclone')
        self.assertTrue(payload.verify_payload(self.source, self.target))

    @unittest.skipIf(os.name == 'nt', 'POSIX bundle symlinks')
    def test_symlink_directory_is_not_followed(self):
        external = Path(self.temporary.name) / 'external'
        external.mkdir()
        (external / 'not-payload').write_bytes(b'outside')
        (self.source / 'link').symlink_to(external, target_is_directory=True)
        (self.target / 'link').symlink_to(external, target_is_directory=True)
        self.assertEqual(payload.verify_payload(self.source, self.target), [])
