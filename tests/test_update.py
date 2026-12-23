"""Tests for the updater's git helpers, against a throwaway local repo and HOME."""
import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src'))


def git(cwd, *args):
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com',
                    '-c', 'commit.gpgsign=false', '-c', 'tag.gpgsign=false',
                    '-C', cwd] + list(args),
                   check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def import_update(test):
    # stub config so the test never depends on a local src/config.py
    fake = types.ModuleType('config')
    fake.version = '0.0.1'
    with mock.patch.dict(sys.modules, {'config': fake}):
        sys.modules.pop('update', None)
        import update
    test.addCleanup(sys.modules.pop, 'update', None)
    return update


class RemoteVersionTest(unittest.TestCase):
    def setUp(self):
        self.update = update = import_update(self)
        # never touch the user's global git config
        patcher = mock.patch.object(update, 'ensure_git_safe_directory')
        patcher.start()
        self.addCleanup(patcher.stop)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        git(self.repo, 'init', '-q')
        git(self.repo, 'remote', 'add', 'origin', self.repo)
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'x')
        git(self.repo, 'tag', '1.4.3')

    def test_annotated_tag_has_no_peeled_suffix(self):
        git(self.repo, 'tag', '-a', '1.5.0', '-m', 'Release 1.5.0')
        self.assertEqual(self.update.check_git_version_remote(self.repo), '1.5.0')

    def test_lightweight_tags_sort_by_version(self):
        git(self.repo, 'tag', '1.10.0')
        git(self.repo, 'tag', '1.9.0')
        self.assertEqual(self.update.check_git_version_remote(self.repo), '1.10.0')


class SafeDirectoryTest(unittest.TestCase):
    def setUp(self):
        self.update = import_update(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.join(tmp.name, 'home')
        self.repo = os.path.join(tmp.name, 'repo')
        self.src = os.path.join(self.repo, 'src')
        os.makedirs(self.home)
        os.makedirs(self.src)
        git(self.repo, 'init', '-q')
        # a throwaway HOME, so the real ~/.gitconfig is never written
        env = mock.patch.dict(os.environ, {'HOME': self.home})
        env.start()
        self.addCleanup(env.stop)
        for var in ('XDG_CONFIG_HOME', 'GIT_CONFIG_GLOBAL'):
            os.environ.pop(var, None)

    def entries(self):
        out = subprocess.run(['git', 'config', '--global', '--get-all', 'safe.directory'],
                             stdout=subprocess.PIPE, universal_newlines=True)
        return out.stdout.splitlines()

    def test_repeated_calls_add_repo_root_once(self):
        for _ in range(3):
            self.update.ensure_git_safe_directory(self.src)
        self.assertEqual(self.entries(), [os.path.abspath(self.repo)])

    def test_wildcard_needs_no_entry(self):
        subprocess.run(['git', 'config', '--global', 'safe.directory', '*'], check=True)
        self.update.ensure_git_safe_directory(self.src)
        self.assertEqual(self.entries(), ['*'])


if __name__ == '__main__':
    unittest.main()
