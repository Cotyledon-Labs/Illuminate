"""scripts/release.py: the version of the project, which three files hold."""
import contextlib
import importlib.util
import io
import os
import shutil
import tempfile
import unittest
from unittest import mock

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

    def set_version(self, version):
        for name, (before, after) in release.VERSION_LINES.items():
            write(os.path.join(self.tmp, name), f'{before}{version}{after}\n')

    def test_bump_raises_one_part_in_every_place(self):
        for part, expected in (('patch', '1.9.10'), ('minor', '1.10.0'), ('major', '2.0.0')):
            with self.subTest(part):
                self.set_version('1.9.9')
                self.assertEqual(release.bump(self.tmp, part), expected)
                self.assertEqual(release.version(self.tmp), expected)

    def test_bump_keeps_the_rest_of_the_files(self):
        old = release.version(self.tmp)
        before = {name: read(os.path.join(self.tmp, name)) for name in release.VERSION_LINES}
        new = release.bump(self.tmp, 'patch')
        for name, (start, end) in release.VERSION_LINES.items():
            self.assertEqual(read(os.path.join(self.tmp, name)), before[name].replace(start + old + end, start + new + end))

    def test_a_version_that_is_not_three_numbers_is_not_bumped(self):
        for bad in ('v1.2.3', '1.2', '1.2.3-rc1'):
            with self.subTest(bad):
                self.set_version(bad)
                with self.assertRaisesRegex(SystemExit, 'not a version'):
                    release.bump(self.tmp, 'patch')
                self.assertEqual(release.version(self.tmp), bad)

    def test_files_that_differ_or_have_no_version_are_refused(self):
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
        out = io.StringIO()
        with mock.patch.object(release, 'ROOT', self.tmp), contextlib.redirect_stdout(out):
            release.main(['bump', 'minor'])
        self.assertEqual(out.getvalue().strip(), release.version(self.tmp))
        for bad in ([], ['bump'], ['bump', '1.2.3'], ['bump', ''], ['other'], ['version', 'x']):
            with self.subTest(bad), self.assertRaises(SystemExit):
                release.main(bad)


if __name__ == '__main__':
    unittest.main()
