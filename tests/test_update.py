"""Tests for the updater's remote version check, against a throwaway local repo."""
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


class RemoteVersionTest(unittest.TestCase):
    def setUp(self):
        # stub config so the test never depends on a local src/config.py
        fake = types.ModuleType('config')
        fake.version = '0.0.1'
        with mock.patch.dict(sys.modules, {'config': fake}):
            sys.modules.pop('update', None)
            import update
        self.update = update
        self.addCleanup(sys.modules.pop, 'update', None)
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


if __name__ == '__main__':
    unittest.main()
