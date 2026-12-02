"""Coverage scope (SPEC §15, amendment 6): "eligible" vs "attached" denominators.

Attachment is measurement presence: a value, an error or an explicit null says the
evaluator was attached to the case-run; no measurement says it was not, or that the
source does not record it. These tests go through check(), load() and the CLI.
"""

import json
import math
from pathlib import Path
from typing import Any, Literal

import pytest

from eval_preflight import CheckConfig, EvalRun, Finding, check, load
from eval_preflight.cli import main
from tests.builders import case, m, run

FIXTURES = Path(__file__).parent / "fixtures"
Scope = Literal["eligible", "attached"]
SCOPES: list[Scope] = ["eligible", "attached"]
UNKNOWN = (
    "; the report does not record whether it was attached there — pass the dataset or use "
    "--coverage-scope attached if this evaluator is case-scoped"
)


def coverage(result_run: EvalRun, **config: Any) -> dict[str, Finding]:
    found = check(result_run, CheckConfig(**config)).by_check("evaluator-coverage")
    return {
        f.details.get("evaluator_id", ""): f for f in found if f.details.get("kind") != "non_finite"
    }


def case_scoped() -> EvalRun:
    """`scoped` is measured on c1 only; `everywhere` on all four case-runs."""
    return run(
        case("c1", m("everywhere", 1.0), m("scoped", 1.0)),
        *[case(c, m("everywhere", 0.5)) for c in ("c2", "c3", "c4")],
    )


# --- defaults and the two denominators ----------------------------------------------


def test_default_scope_is_eligible() -> None:
    assert CheckConfig().coverage_scope == "eligible"
    found = coverage(case_scoped())
    assert found["scoped"].severity == "FAIL"
    assert found["scoped"].message == "scoped scored 1/4 case-runs (25%)" + UNKNOWN
    assert found["scoped"].details["coverage_scope"] == "eligible"


def test_case_scoped_evaluator_fails_eligible_and_passes_attached() -> None:
    eligible = coverage(case_scoped(), coverage_scope="eligible")
    attached = coverage(case_scoped(), coverage_scope="attached")
    assert eligible["scoped"].severity == "FAIL"
    assert attached["scoped"].severity == "PASS"
    assert attached["scoped"].message == "scoped scored 1/1 attached case-runs (100%)"
    assert attached["scoped"].details | {"uncovered_case_runs": None} == {
        "evaluator_id": "scoped",
        "covered": 1,
        "eligible": 1,
        "coverage": 1.0,
        "threshold": 1.0,
        "coverage_scope": "attached",
        "uncovered_case_runs": None,
    }
    assert attached["everywhere"].message == "everywhere scored 4/4 attached case-runs (100%)"


def test_errors_count_in_the_attached_denominator() -> None:
    # Error-only measurements stay uncovered under both scopes.
    flaky = run(
        case("c1", m("flaky", 1.0)),
        *[case(c, m("flaky", None, error="RuntimeError: quota")) for c in ("c2", "c3", "c4")],
    )
    for scope in SCOPES:
        found = coverage(flaky, coverage_scope=scope)["flaky"]
        assert found.severity == "FAIL"
        assert (found.details["covered"], found.details["eligible"]) == (1, 4)
        assert found.details["uncovered_case_runs"] == ["c2", "c3", "c4"]
        # Every uncovered case-run carries an error, so attachment is not in question.
        assert not found.message.endswith(UNKNOWN)


def test_explicit_null_is_attached_and_uncovered() -> None:
    silent = run(case("c1", m("e", 1.0)), case("c2", m("e", None)), case("c3"))
    eligible = coverage(silent, coverage_scope="eligible")["e"]
    attached = coverage(silent, coverage_scope="attached")["e"]
    assert (eligible.details["covered"], eligible.details["eligible"]) == (1, 3)
    assert (attached.details["covered"], attached.details["eligible"]) == (1, 2)
    assert attached.severity == "FAIL"
    assert attached.details["uncovered_case_runs"] == ["c2"]
    assert attached.message == "e scored 1/2 attached case-runs (50%)"


def test_diagnostic_only_when_an_uncovered_case_run_has_no_measurement() -> None:
    nulls_only = run(case("c1", m("e", 1.0)), case("c2", m("e", None)))
    assert coverage(nulls_only)["e"].message == "e scored 1/2 case-runs (50%)"
    absent = run(case("c1", m("e", 1.0)), case("c2", m("e", None)), case("c3"))
    assert coverage(absent)["e"].message == "e scored 1/3 case-runs (33.3%)" + UNKNOWN


def test_diagnostic_does_not_change_severity() -> None:
    # Appended to PASS findings too, when the threshold allows the gap.
    found = coverage(case_scoped(), min_coverage=0.25)["scoped"]
    assert found.severity == "PASS"
    assert found.message.endswith(UNKNOWN)


def test_attached_boundary_at_threshold() -> None:
    partial = run(case("c1", m("e", 1.0)), case("c2", m("e", None)), case("c3"))
    assert coverage(partial, coverage_scope="attached", min_coverage=0.5)["e"].severity == "PASS"
    assert coverage(partial, coverage_scope="attached", min_coverage=0.51)["e"].severity == "FAIL"


def test_attached_keeps_task_failures_out_of_the_denominator() -> None:
    failed = run(
        case("c1", m("e", 1.0)),
        case("c2", m("e", None, error="RuntimeError: x"), task_error="boom"),
    )
    found = coverage(failed, coverage_scope="attached")["e"]
    assert (found.details["covered"], found.details["eligible"]) == (1, 1)
    only_failed = run(case("c1", m("e", None, error="x"), task_error="boom"))
    found = coverage(only_failed, coverage_scope="attached")["e"]
    assert found.severity == "FAIL"
    assert found.message == "e has no eligible attached case-runs"


@pytest.mark.parametrize("scope", SCOPES)
def test_non_finite_values_fail_under_both_scopes(scope: Scope) -> None:
    broken = run(case("c1", m("e", math.nan)), case("c2", m("e", 1.0)), case("c3"))
    found = check(broken, CheckConfig(coverage_scope=scope)).by_check("evaluator-coverage")
    (non_finite,) = [f for f in found if f.details.get("kind") == "non_finite"]
    assert non_finite.severity == "FAIL"
    (main_finding,) = [f for f in found if f.details.get("kind") != "non_finite"]
    assert main_finding.severity == "FAIL"
    assert main_finding.details["covered"] == 1


def test_scope_does_not_touch_the_other_checks() -> None:
    sample = run(
        case("c1", m("e", 1.0), m("s", 0.5)),
        case("c2", m("e", None, error="RuntimeError: x"), m("s", None)),
        case("c3", m("s", 0.5)),
    )
    by_scope = [check(sample, CheckConfig(coverage_scope=scope)) for scope in SCOPES]
    for check_id in (
        "task-failures",
        "evaluator-errors",
        "name-collision",
        "aggregation-consistency",
        "constant-output",
    ):
        eligible, attached = (r.by_check(check_id) for r in by_scope)
        assert eligible == attached, check_id


def test_coverage_scope_rejects_unknown_values() -> None:
    with pytest.raises(ValueError, match="coverage_scope"):
        CheckConfig(coverage_scope="everything")  # type: ignore[arg-type]


# --- golden scenarios ---------------------------------------------------------------


@pytest.mark.parametrize("scope", SCOPES)
@pytest.mark.parametrize("directory", ["", "pydantic_evals"])
def test_scenario_a_fails_under_both_scopes(scope: Scope, directory: str) -> None:
    partial = load(FIXTURES / directory / "partial_coverage.json")
    result = check(partial, CheckConfig(coverage_scope=scope))
    found = {f.details["evaluator_id"]: f for f in result.by_check("evaluator-coverage")}
    assert found["FlakyScore()"].severity == "FAIL"
    assert (
        found["FlakyScore()"].details["covered"],
        found["FlakyScore()"].details["eligible"],
    ) == (
        1,
        4,
    )
    assert found["AlwaysScores()"].severity == "PASS"
    assert result.verdict == "FAIL"


@pytest.mark.parametrize("scope", SCOPES)
@pytest.mark.parametrize("directory", ["", "pydantic_evals"])
def test_scenario_d_passes_under_both_scopes(scope: Scope, directory: str) -> None:
    result = check(load(FIXTURES / directory / "clean_run.json"), CheckConfig(coverage_scope=scope))
    assert result.verdict == "PASS"
    assert {f.severity for f in result.findings} == {"PASS"}


def test_scenario_c_outputs_pass_coverage_under_attached() -> None:
    # Each named output exists on one case; under "attached" that is its denominator.
    # aggregation-consistency still WARNs, which is the point of the scenario.
    result = check(
        load(FIXTURES / "pydantic_evals" / "repeat_divergence.json"),
        CheckConfig(coverage_scope="attached"),
    )
    assert {f.severity for f in result.by_check("evaluator-coverage")} == {"PASS"}
    (group,) = [f for f in result.by_check("aggregation-consistency") if f.details["group"]]
    assert group.severity == "WARN"


# --- baseline-comparability ---------------------------------------------------------


def test_baseline_compares_under_one_scope() -> None:
    # Baseline: `scoped` on 1 of 4. Candidate: on 1 of 3 (case c4 removed). Under
    # "eligible" 1/3 is not lower than 1/4; under "attached" both are 1/1.
    baseline = case_scoped()
    candidate = run(*baseline.cases[:3])
    for scope in SCOPES:
        result = check(candidate, CheckConfig(coverage_scope=scope), baseline=baseline)
        drops = [
            f
            for f in result.by_check("baseline-comparability")
            if f.details.get("kind") == "coverage"
        ]
        assert drops == [], scope


def test_baseline_drop_under_attached_counts_errors_and_nulls() -> None:
    baseline = run(*[case(c, m("e", 1.0)) for c in ("c1", "c2")])
    candidate = run(case("c1", m("e", 1.0)), case("c2", m("e", None)))
    result = check(candidate, CheckConfig(coverage_scope="attached"), baseline=baseline)
    (drop,) = [
        f for f in result.by_check("baseline-comparability") if f.details.get("kind") == "coverage"
    ]
    assert drop.severity == "FAIL"
    assert drop.message == "e coverage dropped from 2/2 (100%) in the baseline to 1/2 (50%)"
    assert drop.details["coverage_scope"] == "attached"


def test_baseline_scope_choice_changes_the_drop_verdict() -> None:
    # Candidate measured `e` on fewer cases but never lost a result. Eligible sees a drop
    # (1/2 < 2/2); attached does not (1/1 vs 2/2). The scope is applied to both runs.
    baseline = run(case("c1", m("e", 1.0)), case("c2", m("e", 1.0)))
    candidate = run(case("c1", m("e", 1.0)), case("c2"))

    def drops(scope: Scope) -> list[Finding]:
        result = check(candidate, CheckConfig(coverage_scope=scope), baseline=baseline)
        return [
            f
            for f in result.by_check("baseline-comparability")
            if f.details.get("kind") == "coverage"
        ]

    assert [f.severity for f in drops("eligible")] == ["FAIL"]
    assert drops("attached") == []


# --- generic input: absent vs explicit null -----------------------------------------


def test_generic_exporters_distinguish_absent_from_explicit_null(tmp_path: Path) -> None:
    def write(name: str, measurements: list[dict[str, Any]]) -> Path:
        rows = [
            {
                "case_id": "c1",
                "measurements": [
                    {"evaluator_id": "e", "display_name": "e", "kind": "score", "value": 1.0}
                ],
            },
            {"case_id": "c2", "measurements": measurements},
        ]
        path = tmp_path / name
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        return path

    absent = load(write("absent.jsonl", []))
    explicit = load(
        write(
            "null.jsonl",
            [{"evaluator_id": "e", "display_name": "e", "kind": "score", "value": None}],
        )
    )
    assert absent.cases[1].measurements == []
    assert explicit.cases[1].measurements[0].value is None
    assert explicit.cases[1].measurements[0].error is None

    assert coverage(absent, coverage_scope="attached")["e"].severity == "PASS"
    assert coverage(explicit, coverage_scope="attached")["e"].severity == "FAIL"
    assert coverage(absent)["e"].message.endswith(UNKNOWN)
    assert not coverage(explicit)["e"].message.endswith(UNKNOWN)


def test_serialized_schema_is_unchanged() -> None:
    # The data model is frozen (SPEC §5): amendment 6 adds no field and no JSON key.
    assert set(EvalRun.model_json_schema()["properties"]) == {
        "name",
        "source",
        "source_version",
        "cases",
        "reported_aggregates",
    }
    sample = case_scoped()
    assert set(sample.model_dump()) == set(EvalRun.model_json_schema()["properties"])
    assert EvalRun.model_validate_json(sample.model_dump_json()) == sample


# --- CLI ----------------------------------------------------------------------------


def generic_file(tmp_path: Path) -> Path:
    rows = []
    for c in case_scoped().cases:
        rows.append(
            {
                "case_id": c.case_id,
                "measurements": [
                    {
                        "evaluator_id": x.evaluator.id,
                        "display_name": x.evaluator.display_name,
                        "kind": x.evaluator.kind,
                        "value": x.value,
                    }
                    for x in c.measurements
                ],
            }
        )
    path = tmp_path / "scoped.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("args", "code"),
    [([], 1), (["--coverage-scope", "eligible"], 1), (["--coverage-scope", "attached"], 0)],
)
def test_cli_accepts_both_scopes(
    tmp_path: Path, args: list[str], code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["check", str(generic_file(tmp_path)), "--json", *args]) == code
    report = json.loads(capsys.readouterr().out)
    scopes = {
        f["details"]["coverage_scope"]
        for f in report["findings"]
        if f["check"] == "evaluator-coverage"
    }
    assert scopes == {args[1] if args else "eligible"}


def test_cli_rejects_an_unknown_scope(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["check", str(generic_file(tmp_path)), "--coverage-scope", "all"])
    assert exc.value.code == 2
    assert "invalid choice: 'all'" in capsys.readouterr().err


def test_cli_scope_applies_to_the_baseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clean = FIXTURES / "pydantic_evals" / "clean_run.json"
    args = ["check", str(clean), "--baseline", str(clean), "--coverage-scope", "attached"]
    assert main(args) == 0
    capsys.readouterr()
