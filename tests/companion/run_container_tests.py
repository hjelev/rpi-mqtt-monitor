"""Run companion tests against a disposable, real Home Assistant container.

Usage: python3 tests/companion/run_container_tests.py
Requires Docker and the official HA 2026.12 image. No ports are published.
"""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile
import uuid


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default="ghcr.io/home-assistant/home-assistant:2026.12.0")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    name = "rpi-companion-test-" + uuid.uuid4().hex[:12]
    def docker(*arguments, timeout=180):
        subprocess.run(["docker", *arguments], check=True, timeout=timeout)
    with tempfile.TemporaryDirectory(prefix="rpi-companion-ha-") as directory:
        Path(directory, "configuration.yaml").write_text("http:\napi:\nconfig:\nonboarding:\nzeroconf:\n")
        try:
            docker("run", "-d", "--name", name,
                   "-v", directory + ":/config",
                   "-v", str(root / "custom_components") + ":/config/custom_components:ro",
                   "-v", str(root) + ":/work:ro", args.image)
            docker("exec", name, "python", "-m", "unittest", "discover", "-s", "/work/tests")
            docker("exec", name, "python", "/work/tests/companion/test_integration.py")
            docker("exec", "-d", name, "python", "/work/tests/companion/agent_fixture.py")
            docker("exec", name, "python", "/work/tests/companion/test_integration.py", "--prepare-restart")
            docker("restart", name)
            docker("exec", "-d", name, "python", "/work/tests/companion/agent_fixture.py")
            docker("exec", name, "python", "/work/tests/companion/test_integration.py", "--verify-restart")
            for pattern in ("test_protocol.py", "test_features.py"):
                docker("exec", name, "python", "-m", "unittest", "discover",
                       "-s", "/work/tests/companion", "-p", pattern, "-v")
            print("PASS companion integration container tests")
        finally:
            subprocess.run(["docker", "logs", "--tail", "35", name], check=False, timeout=20)
            subprocess.run(["docker", "rm", "-f", name], check=False, timeout=30)
            # The HA image writes as root. Return test files to the invoking user so
            # TemporaryDirectory can remove them on ordinary Docker-enabled CI runners.
            ownership = (
                "import os; "
                f"owner=({os.getuid()}, {os.getgid()}); "
                "[(os.chown(base, *owner), "
                "[os.chown(os.path.join(base, name), *owner) for name in files]) "
                "for base, dirs, files in os.walk('/config')]"
            )
            docker("run", "--rm", "--entrypoint", "python",
                   "-v", directory + ":/config", args.image, "-c", ownership)



if __name__ == "__main__":
    main()
