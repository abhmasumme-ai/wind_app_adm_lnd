import runpy
import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


BOOTSTRAP = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "bootstrap.pyw")
)
BootstrapWindow = BOOTSTRAP["BootstrapWindow"]


class BootstrapPythonCompatibilityTests(unittest.TestCase):
    def _check_version(self, version_info):
        bootstrap = object.__new__(BootstrapWindow)
        with (
            patch.object(sys, "version_info", version_info),
            patch.object(BOOTSTRAP["struct"], "calcsize", return_value=8),
        ):
            bootstrap._check_python_compat()

    def test_accepts_python_315(self):
        self._check_version((3, 15, 2, "final", 0))

    def test_rejects_python_316(self):
        with self.assertRaisesRegex(RuntimeError, "Python 3.16"):
            self._check_version((3, 16, 0, "final", 0))
