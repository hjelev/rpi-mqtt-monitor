"""Updater regressions. Run with python -m unittest discover tests."""
from contextlib import redirect_stdout
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "src" / "update.py"
spec = importlib.util.spec_from_file_location("update_under_test", SOURCE)
updater = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"config": types.SimpleNamespace(version="1.0.0")}):
    spec.loader.exec_module(updater)


class RequirementsTests(unittest.TestCase):
    def test_uses_running_interpreter_without_activation(self):
        with patch.object(updater.subprocess, "run") as run:
            self.assertTrue(updater.install_requirements("/tmp/path with spaces/src"))
        self.assertEqual(run.call_args.args[0], [
            sys.executable, "-m", "pip", "install", "-q", "-r",
            "/tmp/path with spaces/requirements.txt",
        ])
        self.assertTrue(run.call_args.kwargs["check"])
        self.assertEqual(run.call_args.kwargs["timeout"], 600)
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_dependency_errors_return_false_instead_of_exiting_thread(self):
        for error in (
            subprocess.CalledProcessError(1, ["pip"]),
            subprocess.TimeoutExpired(["pip"], 600),
            OSError("interpreter unavailable"),
        ):
            with self.subTest(error=error):
                with patch.object(updater.subprocess, "run", side_effect=error):
                    self.assertFalse(updater.install_requirements("/tmp/repo/src"))

    def test_failed_dependencies_stop_before_config_or_version_changes(self):
        progress = []
        result = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with patch.object(updater, "ensure_git_safe_directory"), \
                patch.object(updater.subprocess, "run", return_value=result), \
                patch.object(updater, "install_requirements", return_value=False), \
                patch.object(updater, "update_config_version") as version:
            self.assertFalse(updater.do_update(
                "/tmp/repo/src", "2.0.0", progress_cb=progress.append))
        version.assert_not_called()
        self.assertEqual(progress, [0, 30])

    def test_conflicts_abort_before_installing_dependencies(self):
        head = subprocess.CompletedProcess([], 0, stdout="abc123\n", stderr="")
        pull = subprocess.CompletedProcess([], 0, stdout="Applied autostash.", stderr="")
        conflict = subprocess.CompletedProcess([], 0, stdout="src/config.py.example\n", stderr="")
        with patch.object(updater, "ensure_git_safe_directory"), \
                patch.object(updater, "saved_changes", return_value=None), \
                patch.object(updater.subprocess, "run", side_effect=[head, pull, conflict]) as run, \
                patch.object(updater, "install_requirements") as install:
            self.assertFalse(updater.do_update("/tmp/repo/src"))
        install.assert_not_called()
        self.assertEqual(run.call_args_list[1].args[0][-4:],
                         ["-c", "merge.autoStash=true", "pull", "--ff-only"])


@unittest.skipUnless(os.path.exists("/usr/bin/git"), "git unavailable")
class GitIntegrationTests(unittest.TestCase):
    def git(self, *args, cwd):
        return subprocess.check_output(
            ["/usr/bin/git", "-c", "user.name=Test", "-c",
             "user.email=test@example.invalid", *args],
            cwd=cwd, stderr=subprocess.PIPE, text=True).strip()

    def test_annotated_tag_returns_release_name_without_peeled_suffix(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            self.git("init", cwd=repo)
            self.git("commit", "--allow-empty", "-m", "initial", cwd=repo)
            self.git("tag", "1.4.3", cwd=repo)
            self.git("tag", "-a", "1.5.0", "-m", "release", cwd=repo)
            self.git("remote", "add", "origin", str(repo), cwd=repo)
            with patch.object(updater, "ensure_git_safe_directory"):
                self.assertEqual(updater.check_git_version_remote(str(repo)), "1.5.0")

    def test_fast_forward_preserves_local_configuration_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            origin = Path(directory) / "origin"
            checkout = Path(directory) / "checkout"
            origin.mkdir()
            self.git("init", cwd=origin)
            (origin / "config.py.example").write_text("setting = False\n")
            self.git("add", ".", cwd=origin)
            self.git("commit", "-m", "initial", cwd=origin)
            self.git("clone", str(origin), str(checkout), cwd=origin)
            local = checkout / "config.py.example"
            local.write_text("setting = True\n")
            (origin / "release.txt").write_text("new release\n")
            self.git("add", ".", cwd=origin)
            self.git("commit", "-m", "release", cwd=origin)
            with patch.object(updater, "ensure_git_safe_directory"), \
                    patch.object(updater, "install_requirements", return_value=True), \
                    patch.object(updater, "display_config_differences", return_value=False):
                self.assertTrue(updater.do_update(str(checkout)))
            self.assertEqual(local.read_text(), "setting = True\n")
            self.assertTrue((checkout / "release.txt").exists())

    def test_conflict_with_local_changes_goes_back_and_keeps_them(self):
        with tempfile.TemporaryDirectory() as directory:
            origin = Path(directory) / "origin"
            checkout = Path(directory) / "checkout"
            origin.mkdir()
            self.git("init", cwd=origin)
            for name in ("code.py", "other.py", "stashed.py"):
                (origin / name).write_text("old\n")
            self.git("add", ".", cwd=origin)
            self.git("commit", "-m", "initial", cwd=origin)
            self.git("clone", str(origin), str(checkout), cwd=origin)
            self.git("config", "user.name", "Test", cwd=checkout)
            self.git("config", "user.email", "test@example.invalid", cwd=checkout)
            # an older stash of the user must survive
            (checkout / "stashed.py").write_text("for later\n")
            self.git("stash", cwd=checkout)
            stash = self.git("rev-parse", "refs/stash", cwd=checkout)
            before = self.git("rev-parse", "HEAD", cwd=checkout)
            (checkout / "code.py").write_text("mine\n")
            (checkout / "other.py").write_text("mine too\n")
            (checkout / "untracked.txt").write_text("keep\n")
            (origin / "code.py").write_text("new\n")
            self.git("commit", "-am", "release", cwd=origin)
            with patch.object(updater, "ensure_git_safe_directory"), \
                    patch.object(updater, "install_requirements") as install:
                self.assertFalse(updater.do_update(str(checkout)))
            install.assert_not_called()
            self.assertEqual(self.git("rev-parse", "HEAD", cwd=checkout), before)
            self.assertEqual([(checkout / n).read_text() for n in ("code.py", "other.py", "untracked.txt")],
                             ["mine\n", "mine too\n", "keep\n"])
            self.assertEqual(self.git("diff", "--name-only", "--diff-filter=U", cwd=checkout), "")
            self.assertEqual(self.git("rev-parse", "refs/stash", cwd=checkout), stash)

    def test_conflict_without_saved_changes_touches_nothing(self):
        for stash in (None, "older"):
            with self.subTest(stash=stash), patch.object(updater, "saved_changes", return_value=stash), \
                    patch.object(updater.subprocess, "run") as run:
                updater.undo_conflict("/tmp/repo/src", "abc123", "older")
                run.assert_not_called()

    def test_failed_dependencies_go_back_to_the_previous_version(self):
        with tempfile.TemporaryDirectory() as directory:
            origin = Path(directory) / "origin"
            checkout = Path(directory) / "checkout"
            origin.mkdir()
            self.git("init", cwd=origin)
            (origin / "code.py").write_text("old\n")
            (origin / "local.txt").write_text("default\n")
            self.git("add", ".", cwd=origin)
            self.git("commit", "-m", "initial", cwd=origin)
            self.git("clone", str(origin), str(checkout), cwd=origin)
            before = self.git("rev-parse", "HEAD", cwd=checkout)
            (checkout / "local.txt").write_text("edited\n")
            (origin / "code.py").write_text("new\n")
            self.git("commit", "-am", "release", cwd=origin)
            with patch.object(updater, "ensure_git_safe_directory"), \
                    patch.object(updater, "install_requirements", return_value=False):
                self.assertFalse(updater.do_update(str(checkout)))
            self.assertEqual(self.git("rev-parse", "HEAD", cwd=checkout), before)
            self.assertEqual((checkout / "code.py").read_text(), "old\n")
            self.assertEqual((checkout / "local.txt").read_text(), "edited\n")


class FileOwnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        (self.root / ".git" / "objects").mkdir(parents=True)
        (self.root / "src").mkdir()
        self.config = self.root / "src" / "config.py"
        self.config.write_text('version = "1"\nqos = 1\n')

    def test_config_keeps_its_permissions(self):
        for mode in (0o600, 0o644):
            self.config.chmod(mode)
            with redirect_stdout(io.StringIO()):
                updater.update_config_version("2", str(self.config.parent))
            self.assertEqual(self.config.stat().st_mode & 0o777, mode)
            self.assertEqual(self.config.read_text(), 'version = "2"\nqos = 1\n')

    def test_only_the_version_setting_is_changed(self):
        rest = '# old version = 1\nmy_version = "x"\ndef f():\n    version = 3\n'
        self.config.write_text('version="1"\n' + rest)
        updater.update_config_version("2", str(self.config.parent))
        self.assertEqual(self.config.read_text(), 'version = "2"\n' + rest)

    def test_only_files_of_root_are_given_to_the_user(self):
        root_owned = {str(self.root / ".git" / "objects"), str(self.config)}
        real_lstat = os.lstat

        def lstat(path, **kwargs):
            info = list(real_lstat(path, **kwargs))
            info[4] = 0 if str(path) in root_owned else 1000  # st_uid
            return os.stat_result(info)
        owner = types.SimpleNamespace(st_uid=1234, st_gid=1235)
        with patch.object(updater.os, "geteuid", return_value=0), \
                patch.object(updater.os, "stat", return_value=owner), \
                patch.object(updater.os, "lstat", lstat), \
                patch.object(updater.os.path, "exists", return_value=True), \
                patch.object(updater.os, "chown") as chown:
            updater.restore_ownership(str(self.root / "src"))
        self.assertEqual({c.args for c in chown.call_args_list},
                         {(path, 1234, 1235) for path in root_owned})
        self.assertTrue(all(c.kwargs == {"follow_symlinks": False} for c in chown.call_args_list))

    def test_ownership_is_restored_after_a_failed_update_too(self):
        with patch.object(updater, "_do_update", side_effect=OSError), \
                patch.object(updater, "restore_ownership") as restore, \
                self.assertRaises(OSError):
            updater.do_update("/tmp/repo/src")
        restore.assert_called_once_with("/tmp/repo/src")


if __name__ == "__main__":
    unittest.main()
