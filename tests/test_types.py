"""The type check: item schema v1 and the working view are TypedDicts (see schema.py), and mypy holds every module to
them. Skipped when mypy isn't installed (pip install -r requirements-dev.txt). Run: python3 -m unittest discover tests"""
import os, subprocess, sys, unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")

try:
    import mypy  # noqa: F401
except ImportError:
    mypy = None


@unittest.skipIf(mypy is None, "mypy not installed")
class Types(unittest.TestCase):
    def test_every_module_type_checks(self):
        r = subprocess.run([sys.executable, "-m", "mypy", "--config-file", "mypy.ini"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
