"""Real Git annotated-tag version detection; no remote network or service actions."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("update_test_module", ROOT / "src/update.py")
module = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"config": types.SimpleNamespace(version="1.0.0")}):
    spec.loader.exec_module(module)

class UpdateVersionTests(unittest.TestCase):
    def test_annotated_tag_has_no_peeled_ref_suffix(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote = root / "remote.git"
            checkout = root / "checkout"
            def git(*args):
                return subprocess.run(["git", *map(str, args)], check=True, capture_output=True, text=True)
            git("init", "--bare", remote)
            git("init", checkout)
            git("-C", checkout, "config", "user.name", "Unit Test")
            git("-C", checkout, "config", "user.email", "test@example.invalid")
            (checkout / "example").write_text("test")
            git("-C", checkout, "add", "example")
            git("-C", checkout, "commit", "-m", "fixture")
            git("-C", checkout, "tag", "1.4.0")
            git("-C", checkout, "tag", "-a", "1.5.0", "-m", "annotated release")
            git("-C", checkout, "remote", "add", "origin", remote)
            git("-C", checkout, "push", "--tags", "origin")
            with patch.object(module, "ensure_git_safe_directory"):
                self.assertEqual(module.check_git_version_remote(str(checkout)), "1.5.0")

    def test_no_tags_falls_back_to_installed_version(self):
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(["git", "init", "--bare", directory], check=True, capture_output=True)
            with patch.object(module, "ensure_git_safe_directory"):
                self.assertEqual(module.check_git_version_remote(directory), "1.0.0")
