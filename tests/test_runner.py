"""Import errors in the offline test runner."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import __main__ as runner


class TestImports(unittest.TestCase):
    def test_only_missing_optional_packages_skip_a_file(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("sys.modules"):
            path = Path(tmp) / "test_import.py"
            for name in ("tests.missing_helper", "dsfforza.missing", "misspelled_module"):
                path.write_text(f"import {name}")
                with self.subTest(name=name), self.assertRaises(ModuleNotFoundError):
                    runner.load(path)

            path.write_text("import lupa")
            with mock.patch.dict("sys.modules", {"lupa": None}):
                result = unittest.TestResult()
                runner.load(path).run(result)
            self.assertEqual(len(result.skipped), 1)
            self.assertIn("lupa", result.skipped[0][1])
