"""Structural guards on the test suite itself.

This exists because of a real incident. During step 1 of the conversion a scripted edit to a test
file corrupted a paragraph boundary and *duplicated four test methods*. Python resolves a redefined
method by keeping the last one and `unittest` reports by name, so the suite went from eleven real
tests to seven real ones and eleven reported -- green, with four silently dead. Nothing else in the
gate noticed: the goldens, the falsifiability cases and the budget floors all still passed while
the suite that runs them had quietly got smaller.

That failure mode is invisible to exactly the checks a careful author relies on, so it gets its own.
It is structural rather than behavioural, cheap, and fires on the real shape of the mistake: two
definitions, one name, one scope.
"""

import ast
import collections
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent


def _python_files():
    yield from sorted(TESTS.glob("test_*.py"))
    for sub in ("tools/ui", "dashboard"):
        root = REPO / sub
        if root.is_dir():
            yield from sorted(root.rglob("*.py"))


def _duplicates(path):
    tree = ast.parse(path.read_text(), filename=str(path))
    out = []
    for scope in [tree] + [n for n in ast.walk(tree)
                           if isinstance(n, (ast.ClassDef, ast.FunctionDef))]:
        names = [c.name for c in scope.body
                 if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        for name, count in collections.Counter(names).items():
            if count > 1:
                where = getattr(scope, "name", "<module>")
                out.append(f"{path.relative_to(REPO)}::{where}.{name} x{count}")
    return out


class SuiteShape(unittest.TestCase):
    def test_no_method_is_defined_twice_in_the_same_scope(self):
        """A redefined test is not a second test; it is a deleted one.

        Shadowing is legal Python and fatal to a suite: the earlier body stops existing while
        its name still appears in the run log.
        """
        offenders = []
        for path in _python_files():
            offenders += _duplicates(path)
        self.assertEqual(
            offenders, [],
            "duplicate definitions shadow earlier ones, so tests report without running:\n  "
            + "\n  ".join(offenders))

    def test_every_test_file_actually_collects_tests(self):
        """A module-level import error turns a file into zero tests, and a discovery run that
        matched nothing still exits 0 -- so a silent rename can delete a suite just as quietly.

        Async definitions count: a module whose every case drives a coroutine is exactly the file
        this guard would otherwise wave through while collecting nothing from it.
        """
        for path in sorted(TESTS.glob("test_*.py")):
            tree = ast.parse(path.read_text(), filename=str(path))
            found = any(
                isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name.startswith("test_")
                for n in ast.walk(tree))
            self.assertTrue(found, f"{path.name} defines no test functions")


if __name__ == "__main__":
    unittest.main()
