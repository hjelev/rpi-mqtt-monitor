"""Updater regressions. Run with python -m unittest discover tests."""
import importlib.util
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
        pull = subprocess.CompletedProcess([], 0, stdout="Applied autostash.", stderr="")
        conflict = subprocess.CompletedProcess([], 0, stdout="src/config.py.example\n", stderr="")
        with patch.object(updater, "ensure_git_safe_directory"), \
                patch.object(updater.subprocess, "run", side_effect=[pull, conflict]) as run, \
                patch.object(updater, "install_requirements") as install:
            self.assertFalse(updater.do_update("/tmp/repo/src"))
        install.assert_not_called()
        self.assertEqual(run.call_args_list[0].args[0][-4:],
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


if __name__ == "__main__":
    unittest.main()
