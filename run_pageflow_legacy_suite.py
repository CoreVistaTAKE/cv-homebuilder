"""Run the existing PageFlowAI2 regression suite against this exact checkout.

The historical tests contain a machine-specific APP_DIR.  This runner loads
the candidate's main.py as ``main`` first, so those tests exercise the exact
candidate without changing the canonical folder or the historical test files.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if not spec or not spec.loader:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tests-dir", required=True)
    parser.add_argument("--json-output")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent
    tests_dir = Path(args.tests_dir).resolve()
    test_files = sorted(tests_dir.glob("test_*.py"))
    if not test_files:
        raise RuntimeError("legacy tests were not found")

    os.environ.setdefault("CVHB_HELP_MODE", "1")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    load_module("main", root / "main.py")

    suite = unittest.TestSuite()
    loader = unittest.defaultTestLoader
    for index, path in enumerate(test_files):
        module = load_module(f"pageflow_legacy_test_{index}", path)
        suite.addTests(loader.loadTestsFromModule(module))

    result = unittest.TextTestRunner(verbosity=1).run(suite)
    record = {
        "status": "PASS" if result.wasSuccessful() else "FAIL",
        "candidate": str(root),
        "test_files": [str(path) for path in test_files],
        "tests": int(result.testsRun),
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
    }
    print(json.dumps(record, ensure_ascii=False, sort_keys=True))
    if args.json_output:
        output = Path(args.json_output).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
