"""setup.sh: where the data folder is, and what survives a new copy of the project folder."""
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVERS = '[{"id": "radiance", "type": "radiance", "url": "http://127.0.0.1:8000", "api_key_env": "RADIANCE_API_KEY"}]'


def read(path):
    with open(path) as f:
        return f.read()


def write(path, text=''):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)


class SetupTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = os.path.realpath(folder.name)
        self.project, self.home = os.path.join(self.tmp, 'illuminate'), os.path.join(self.tmp, 'home')
        os.makedirs(self.home)
        os.makedirs(os.path.join(self.tmp, 'bin'))
        docker = os.path.join(self.tmp, 'bin', 'docker')
        write(docker, '#!/bin/sh\nexit 0\n')
        os.chmod(docker, 0o755)
        self.new_copy()

    def new_copy(self):
        """Replace the whole project folder, as an update does."""
        shutil.rmtree(self.project, ignore_errors=True)
        os.makedirs(self.project)
        for name in ('setup.sh', '.env.example'):
            shutil.copy(os.path.join(ROOT, name), self.project)

    def run_setup(self, **env):
        base = {'PATH': os.path.join(self.tmp, 'bin') + ':/usr/bin:/bin', 'HOME': self.home}
        done = subprocess.run(['sh', os.path.join(self.project, 'setup.sh'), '--no-start'], env={**base, **env},
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def seed(self, folder, key='k1'):
        write(os.path.join(folder, 'servers.json'), SERVERS)
        if key:
            write(os.path.join(folder, '.env'), f'RADIANCE_API_KEY={key}\n')

    def values(self, path):
        pairs = (line.split('=', 1) for line in read(path).splitlines() if '=' in line and not line.startswith('#'))
        return dict(pairs)

    def local(self):
        return self.values(os.path.join(self.project, '.env'))

    def test_a_new_install_keeps_its_data_in_the_home_folder(self):
        data = os.path.join(self.home, 'illuminate-data')
        self.seed(data)
        self.run_setup()
        self.assertEqual(self.local()['ILLUMINATE_DATA'], data)
        self.assertTrue(os.path.isfile(os.path.join(data, 'compose.override.yaml')))
        self.assertFalse(os.path.exists(os.path.join(self.project, 'data')))

    def test_an_install_with_data_in_the_project_folder_stays_there(self):
        self.seed(os.path.join(self.project, 'data'))
        self.run_setup()
        self.assertEqual(self.local()['ILLUMINATE_DATA'], './data')

    def test_a_new_copy_of_the_project_gets_the_keys_and_settings_back(self):
        data = os.path.join(self.home, 'illuminate-data')
        self.seed(data, key=None)
        write(os.path.join(self.project, '.env'), 'RADIANCE_API_KEY=secret\nPORT=9000\n')
        self.run_setup()
        self.new_copy()
        self.run_setup()
        self.assertEqual(self.local(), {'RADIANCE_API_KEY': 'secret', 'PORT': '9000', 'ILLUMINATE_DATA': data})
        saved = self.values(os.path.join(data, '.env'))
        self.assertEqual(saved, {'RADIANCE_API_KEY': 'secret', 'PORT': '9000'})  # the folder path is not part of it
        self.assertEqual(os.stat(os.path.join(data, '.env')).st_mode & 0o777, 0o600)

    def test_an_edit_in_the_project_env_replaces_the_saved_value(self):
        data = os.path.join(self.home, 'illuminate-data')
        self.seed(data, key='old')
        write(os.path.join(self.project, '.env'), 'RADIANCE_API_KEY=new\n')
        self.run_setup()
        self.assertEqual(self.values(os.path.join(data, '.env'))['RADIANCE_API_KEY'], 'new')

    def test_the_shell_variable_wins_over_env(self):
        chosen = os.path.join(self.tmp, 'my data')
        self.seed(chosen)
        write(os.path.join(self.project, '.env'), 'ILLUMINATE_DATA=./data\n')
        self.run_setup(ILLUMINATE_DATA=chosen)
        self.assertEqual(self.local()['ILLUMINATE_DATA'], chosen)

    def test_a_leading_tilde_in_env_means_the_home_folder(self):
        data = os.path.join(self.home, 'kept')
        self.seed(data)
        write(os.path.join(self.project, '.env'), 'ILLUMINATE_DATA=~/kept\n')
        self.run_setup()
        self.assertEqual(self.local()['ILLUMINATE_DATA'], data)


if __name__ == '__main__':
    unittest.main()
