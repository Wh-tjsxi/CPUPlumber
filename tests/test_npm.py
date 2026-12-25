import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from cpuplumber import __version__

ROOT = Path(__file__).parent.parent
LAUNCHER = ROOT / "npm" / "cpuplumber"
AS_OLD_PYTHON = (
    "import runpy, sys\n"
    "sys.version_info = (3, 9, 6)\n"
    "sys.argv = sys.argv[1:]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n"
)


class NpmPackage(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)

    def call(self, *command):
        environment = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        return subprocess.run(
            command,
            env={**environment, "PATH": str(self.folder)},
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_every_package_file_names_the_same_version(self):
        npm = json.loads((ROOT / "package.json").read_text())
        python = tomllib.loads((ROOT / "pyproject.toml").read_text())
        self.assertEqual(npm["version"], __version__)
        self.assertEqual(python["project"]["version"], __version__)

    def test_the_launcher_finds_the_source_through_a_link(self):
        link = self.folder / "cpuplumber"
        link.symlink_to(LAUNCHER)
        result = self.call(sys.executable, str(link), "--version")
        self.assertEqual(result.stdout, f"cpuplumber {__version__}\n", result.stderr)

    def test_an_old_python_hands_over_to_a_newer_one_that_works(self):
        self.program("python3.13", "exit 127")
        self.program("python3.12", f'exec "{sys.executable}" "$@"')
        result = self.call(sys.executable, "-c", AS_OLD_PYTHON, str(LAUNCHER), "--version")
        self.assertEqual(result.stdout, f"cpuplumber {__version__}\n", result.stderr)

    def test_an_old_python_alone_is_refused_with_a_reason(self):
        result = self.call(sys.executable, "-c", AS_OLD_PYTHON, str(LAUNCHER), "--version")
        self.assertEqual(result.returncode, 125)
        self.assertIn("needs Python 3.11 or newer; python3 here is 3.9", result.stderr)

    def program(self, name, line):
        path = self.folder / name
        path.write_text(f"#!/bin/sh\n{line}\n")
        path.chmod(0o755)


if __name__ == "__main__":
    unittest.main()
