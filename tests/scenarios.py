"""The golden scenarios as real pydantic-evals datasets, from scripts/make_fixtures.py.

The in-memory tests run the same definitions that generated the JSON fixtures, so
both paths are checked against one source of truth. Needs pydantic-evals (dev group).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from pydantic_evals.reporting import EvaluationReport

from eval_preflight import EvalRun, check

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "make_fixtures.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("make_fixtures", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered first: dataclasses resolve string annotations through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


make_fixtures = _load()
SCENARIOS: list[str] = list(make_fixtures.SCENARIOS)


def run_scenario(name: str) -> Any:
    """The EvaluationReport of one scenario, produced by the real library."""
    return make_fixtures.run_scenario(name)


def has_stable_judge_keys(report: EvaluationReport[str, str, Any]) -> bool:
    """Probe #20422 on the live name_shift report, independently of the version."""
    c2 = next(case for case in report.cases if case.name == "c2")
    (key,) = c2.scores
    assert key in {"Judge", "Judge_2"}
    return key == "Judge_2"


def assert_fixed_name_shift(run: EvalRun) -> None:
    assert run.reported_aggregates == {"Judge": 0.0, "Judge_2": 1.0}
    result = check(run)
    assert [f.severity for f in result.by_check("name-collision")] == ["PASS"]
    failures = [f for f in result.findings if f.severity == "FAIL"]
    assert result.verdict == "FAIL"
    assert len(failures) == 2
    coverage, errors = sorted(failures, key=lambda f: f.check)
    assert coverage.check == "evaluator-coverage"
    assert errors.check == "evaluator-errors"
    assert coverage.details["evaluator_id"] == errors.details["evaluator_id"] == "Judge('strict')"
    assert (coverage.details["covered"], coverage.details["eligible"]) == (1, 4)
    assert (errors.details["errored"], errors.details["eligible"]) == (3, 4)
