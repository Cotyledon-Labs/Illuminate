"""scripts/release.py: the version of the project, which three files hold."""
import contextlib
import importlib.util
import io
import os
import shutil
import tempfile
import unittest

from tests.test_setup import ROOT, read, write

spec = importlib.util.spec_from_file_location('release', os.path.join(ROOT, 'scripts', 'release.py'))
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class VersionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = folder.name
        for name in release.VERSION_LINES:
            os.makedirs(os.path.dirname(os.path.join(self.tmp, name)), exist_ok=True)
            shutil.copy(os.path.join(ROOT, name), os.path.join(self.tmp, name))

    def test_the_project_has_one_version(self):
        self.assertRegex(release.version(ROOT), r'^\d+\.\d+\.\d+$')

    def test_bump_changes_every_place(self):
        release.bump(self.tmp, '12.3.4')
        self.assertEqual(release.version(self.tmp), '12.3.4')
        for name in release.VERSION_LINES:
            self.assertIn('12.3.4', read(os.path.join(self.tmp, name)))

    def test_versions_that_differ_or_are_not_three_numbers_are_refused(self):
        for bad in ('v1.2.3', '1.2', '1.2.3-rc1', '1.2.3\n', ''):
            with self.subTest(bad), self.assertRaises(SystemExit):
                release.bump(self.tmp, bad)
        write(os.path.join(self.tmp, 'compose.yaml'), '    image: illuminate:9.9.9\n')
        with self.assertRaisesRegex(SystemExit, '9.9.9'):
            release.version(self.tmp)
        write(os.path.join(self.tmp, 'compose.yaml'), 'services:\n')
        with self.assertRaisesRegex(SystemExit, 'compose.yaml'):
            release.version(self.tmp)

    def test_the_command_line(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            release.main(['version'])
        self.assertEqual(out.getvalue().strip(), release.version(ROOT))
        for bad in ([], ['bump'], ['other'], ['version', 'x']):
            with self.subTest(bad), self.assertRaises(SystemExit):
                release.main(bad)


if __name__ == '__main__':
    unittest.main()
