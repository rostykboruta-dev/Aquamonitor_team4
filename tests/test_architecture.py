"""Architecture rules of docs/spec.md, section 0, checked on the source code.

The files of the package are read with `ast`, nothing is imported or run.
The test fails when a module imports a part of the package that the table
"Modules and allowed imports" does not allow (rule 1), or when print, input,
sys.exit or messagebox is called below the presentation layer (rule 2).
"""
import ast
import unittest
from pathlib import Path

PACKAGE = "aquamonitor"
SRC = Path(__file__).resolve().parent.parent / "src" / PACKAGE

# Module -> parts of the package it may import. Keep it in step with the table
# "Modules and allowed imports" in docs/spec.md, section 0.
ALLOWED: dict[str, set[str]] = {
    "__main__": {"cli", "ui"},
    "__init__": {"domain"},  # re-exports the domain classes
    "cli": {"services", "analytics", "domain", "infra"},
    "ui": {"services", "analytics", "domain", "infra"},
    "services": {"dataio", "core", "analytics", "domain", "infra"},
    "dataio": {"domain", "infra"},
    "core": {"domain", "infra"},
    "analytics": {"domain", "infra"},
    "domain": set(),
    "infra": set(),
}

# Only these modules talk to the user.
PRESENTATION = {"__main__", "cli", "ui"}


def module_of(path: Path) -> str:
    """Return the module a file belongs to: core.py and core/metrics.py are both "core"."""
    return path.relative_to(SRC).with_suffix("").parts[0]


def package_of(path: Path) -> list[str]:
    """Return the package of a file, e.g. ["aquamonitor", "core"] for core/metrics.py."""
    return [PACKAGE, *path.relative_to(SRC).parent.parts]


def imported_modules(source: str, package: list[str]) -> set[str]:
    """Return the modules of the package that `source` imports, wherever the import is.

    Args:
        source: Python code of one file.
        package: Package of that file (see package_of); relative imports start from it.
    """
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            targets = [alias.name.split(".") for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = package[:len(package) - node.level + 1] if node.level else []
            module = base + (node.module.split(".") if node.module else [])
            if module == [PACKAGE]:
                # "from aquamonitor import core" or "from . import core": the names are modules,
                # anything else comes from __init__.py.
                targets = [[PACKAGE, a.name if a.name in ALLOWED else "__init__"]
                           for a in node.names]
            else:
                targets = [module]
        else:
            continue
        found.update(parts[1] if len(parts) > 1 else "__init__"
                     for parts in targets if parts[0] == PACKAGE)
    return found


def user_io_calls(source: str) -> list[str]:
    """Return the calls of print, input, sys.exit and messagebox in `source`, by line."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in ("print", "input"):
            found.append((node.lineno, func.id))
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            owner = func.value.id
            if (owner, func.attr) == ("sys", "exit") or owner == "messagebox":
                found.append((node.lineno, f"{owner}.{func.attr}"))
    return [f"{name} (line {line})" for line, name in sorted(found)]


def package_files() -> list[Path]:
    """Return every .py file of the package."""
    return sorted(SRC.rglob("*.py"))


class TestArchitecture(unittest.TestCase):
    """The rules hold for the real code of the package."""

    def test_every_module_is_in_the_table(self) -> None:
        for path in package_files():
            with self.subTest(path.relative_to(SRC).as_posix()):
                self.assertIn(module_of(path), ALLOWED,
                              "add the module to the table in docs/spec.md and to ALLOWED")

    def test_modules_import_only_what_the_table_allows(self) -> None:
        for path in package_files():
            module = module_of(path)
            allowed = ALLOWED.get(module, set())
            imported = imported_modules(path.read_text(encoding="utf-8"), package_of(path))
            forbidden = imported - allowed - {module}
            with self.subTest(path.relative_to(SRC).as_posix()):
                self.assertFalse(forbidden, f"{module} imports {sorted(forbidden)}; "
                                            f"allowed: {sorted(allowed)} (docs/spec.md, section 0)")

    def test_no_user_input_or_output_below_the_presentation_layer(self) -> None:
        for path in package_files():
            if module_of(path) in PRESENTATION:
                continue
            with self.subTest(path.relative_to(SRC).as_posix()):
                self.assertEqual(user_io_calls(path.read_text(encoding="utf-8")), [],
                                 "return data or raise an exception; cli and ui show it")


class TestChecker(unittest.TestCase):
    """The checker finds every kind of import and call, or the rules above prove nothing."""

    def test_finds_absolute_relative_and_lazy_imports(self) -> None:
        source = (
            "import numpy as np\n"
            "import aquamonitor.dataio\n"
            "from aquamonitor.core import naive_forecast\n"
            "from aquamonitor import infra\n"
            "from .domain import Series\n"
            "def later():\n"
            "    from . import analytics\n"
        )
        self.assertEqual(imported_modules(source, [PACKAGE]),
                         {"dataio", "core", "infra", "domain", "analytics"})

    def test_imports_inside_a_subpackage_count_for_its_module(self) -> None:
        """core/metrics.py: ._checks stays inside core, ..domain is domain."""
        source = "from ._checks import _validate\nfrom ..domain import Series\n"
        self.assertEqual(imported_modules(source, [PACKAGE, "core"]), {"core", "domain"})

    def test_bad_code_is_reported(self) -> None:
        source = (
            "import sys\n"
            "from aquamonitor.cli import main\n"
            "def run():\n"
            "    print('done')\n"
            "    sys.exit(1)\n"
            "    messagebox.showerror('AquaMonitor', 'error')\n"
        )
        self.assertEqual(imported_modules(source, [PACKAGE]) - ALLOWED["core"], {"cli"})
        self.assertEqual(user_io_calls(source),
                         ["print (line 4)", "sys.exit (line 5)", "messagebox.showerror (line 6)"])


if __name__ == "__main__":
    unittest.main()
