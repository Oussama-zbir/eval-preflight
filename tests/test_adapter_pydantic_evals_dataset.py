"""Dataset-aware pydantic-evals loading (SPEC §15, amendment 6), on the real library.

A report records results, not which evaluators were attached to which case. With the
Dataset that produced it, from_pydantic_evals / load / check_pydantic_evals match each
case-run to its dataset case, emit explicit null measurements for attached evaluators
that produced nothing, and default coverage to the "attached" scope.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import Equals, Evaluator, EvaluatorContext, IsInstance
from pydantic_evals.reporting import EvaluationReport

from eval_preflight import (
    CheckConfig,
    EvalRun,
    Finding,
    LoadError,
    check,
    check_pydantic_evals,
    from_pydantic_evals,
    load,
)
from tests.scenarios import (
    SCENARIOS,
    assert_fixed_name_shift,
    has_stable_judge_keys,
    make_fixtures,
    run_scenario,
)

FIXTURES = Path(__file__).parent / "fixtures" / "pydantic_evals"
UNKNOWN = "; the report does not record whether it was attached there"


async def echo(inputs: str) -> str:
    return inputs


@dataclass
class WhenLong(Evaluator[str, str, Any]):
    """Named outputs only for long inputs; {} otherwise (like ValidateTimeRange's errors)."""

    def evaluate(self, ctx: EvaluatorContext[str, str, Any]) -> dict[str, bool]:
        if len(ctx.inputs) < 3:
            return {}
        return {"is_long": True}


def coverage(findings: list[Finding]) -> dict[str, Finding]:
    return {f.details["evaluator_id"]: f for f in findings if f.details.get("kind") != "non_finite"}


def scoped_dataset() -> Dataset[str, str, None]:
    """IsInstance attached to c1 only; Equals attached to every case."""
    cases: list[Case[str, str, None]] = [
        Case(name="c1", inputs="x", evaluators=(IsInstance(type_name="str"),))
    ]
    cases += [Case(name=name, inputs="x") for name in ("c2", "c3", "c4")]
    return Dataset[str, str, None](name="scoped", cases=cases, evaluators=[Equals(value="x")])


def evaluate(dataset: Dataset[str, str, None], repeat: int = 1) -> EvaluationReport[Any, Any, Any]:
    return dataset.evaluate_sync(echo, progress=False, repeat=repeat, max_concurrency=1)


# --- case-scoped evaluators ---------------------------------------------------------


def test_case_scoped_evaluator_passes_with_the_dataset() -> None:
    dataset = scoped_dataset()
    report = evaluate(dataset)

    result = check_pydantic_evals(report, dataset=dataset)
    found = coverage(result.by_check("evaluator-coverage"))
    assert found["IsInstance('str')"].severity == "PASS"
    assert found["IsInstance('str')"].message == (
        "IsInstance('str') scored 1/1 attached case-runs (100%)"
    )
    assert found["Equals('x')"].details["coverage_scope"] == "attached"
    assert result.verdict == "PASS"


def test_explicit_eligible_overrides_the_dataset_default() -> None:
    dataset = scoped_dataset()
    report = evaluate(dataset)

    result = check_pydantic_evals(report, CheckConfig(coverage_scope="eligible"), dataset=dataset)
    found = coverage(result.by_check("evaluator-coverage"))["IsInstance('str')"]
    assert found.severity == "FAIL"
    # The dataset says where it was not attached, so no attachment-unknown hint.
    assert found.message == "IsInstance('str') scored 1/4 case-runs (25%)"


def test_case_scoped_evaluator_without_the_dataset() -> None:
    report = evaluate(scoped_dataset())
    eligible = coverage(check_pydantic_evals(report).by_check("evaluator-coverage"))
    attached = coverage(
        check_pydantic_evals(report, CheckConfig(coverage_scope="attached")).by_check(
            "evaluator-coverage"
        )
    )
    assert eligible["IsInstance('str')"].severity == "FAIL"
    assert UNKNOWN in eligible["IsInstance('str')"].message
    assert attached["IsInstance('str')"].severity == "PASS"


def test_dataset_adds_nothing_when_every_attached_evaluator_produced() -> None:
    dataset = scoped_dataset()
    report = evaluate(dataset)
    with_dataset = from_pydantic_evals(report, dataset=dataset)
    assert with_dataset.cases == from_pydantic_evals(report).cases


# --- evaluators that return {} ------------------------------------------------------


def silent_dataset() -> Dataset[str, str, None]:
    cases = [Case(name="short", inputs="x"), Case(name="long", inputs="xxxx")]
    return Dataset[str, str, None](name="silent", cases=cases, evaluators=[WhenLong()])


def test_empty_dict_evaluator_without_the_dataset() -> None:
    # Trade-off: with no attachment record, "attached" cannot tell a deliberate {} from a
    # result lost on the way, so the output id passes on the one case-run it exists on.
    report = evaluate(silent_dataset())
    run = from_pydantic_evals(report)
    assert [len(c.measurements) for c in run.cases] == [0, 1]

    eligible = coverage(check(run).by_check("evaluator-coverage"))
    attached = coverage(
        check(run, CheckConfig(coverage_scope="attached")).by_check("evaluator-coverage")
    )
    assert eligible["WhenLong()[is_long]"].severity == "FAIL"
    assert attached["WhenLong()[is_long]"].severity == "PASS"


def test_attached_evaluator_that_produced_nothing_is_an_explicit_null() -> None:
    dataset = silent_dataset()
    run = from_pydantic_evals(evaluate(dataset), dataset=dataset)

    short, long = run.cases
    (null,) = short.measurements
    # Filed under the id a failure of this evaluator would get; no output key invented.
    assert null.evaluator.id == "WhenLong()"
    assert null.evaluator.display_name == "WhenLong"
    assert (null.value, null.error) == (None, None)
    assert [x.evaluator.id for x in long.measurements] == ["WhenLong()[is_long]"]

    result = check(run)
    found = coverage(result.by_check("evaluator-coverage"))
    assert found["WhenLong()"].severity == "FAIL"
    assert found["WhenLong()"].message == "WhenLong() scored 0/1 attached case-runs (0%)"
    assert found["WhenLong()[is_long]"].severity == "PASS"
    # A null is not an error, a value or a collision.
    assert {f.severity for f in result.by_check("evaluator-errors")} == {"PASS"}
    assert {f.severity for f in result.by_check("name-collision")} == {"PASS"}


# --- repeats, task failures, golden scenarios ---------------------------------------


def test_repeats_carry_attachment_per_case_run() -> None:
    dataset = scoped_dataset()
    run = from_pydantic_evals(evaluate(dataset, repeat=2), dataset=dataset)
    assert len(run.cases) == 8
    measured = {
        (c.case_id, c.run_index): sorted(x.evaluator.id for x in c.measurements) for c in run.cases
    }
    assert measured[("c1", 0)] == measured[("c1", 1)] == ["Equals('x')", "IsInstance('str')"]
    assert measured[("c2", 1)] == ["Equals('x')"]
    assert check(run).verdict == "PASS"

    silent = silent_dataset()
    run = from_pydantic_evals(evaluate(silent, repeat=2), dataset=silent)
    nulls = [(c.case_id, c.run_index) for c in run.cases for x in c.measurements if x.value is None]
    assert nulls == [("short", 0), ("short", 1)]


def test_failed_tasks_get_no_null_measurements() -> None:
    async def fails_on_c2(inputs: str) -> str:
        if inputs == "c2":
            raise RuntimeError("model down")
        return inputs

    cases = [Case(name=name, inputs=name) for name in ("c1", "c2")]
    dataset = Dataset[str, str, None](name="down", cases=cases, evaluators=[Equals(value="c1")])
    run = from_pydantic_evals(
        dataset.evaluate_sync(fails_on_c2, progress=False, max_concurrency=1), dataset=dataset
    )
    (failed,) = [c for c in run.cases if c.task_error]
    assert failed.measurements == []
    found = coverage(check(run).by_check("evaluator-coverage"))["Equals('c1')"]
    assert (found.details["covered"], found.details["eligible"]) == (1, 1)


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_golden_datasets_add_no_nulls(scenario: str) -> None:
    # Every golden evaluator is dataset-wide and produces a value or a failure.
    dataset, _, _ = make_fixtures.SCENARIOS[scenario]
    report = run_scenario(scenario)
    run = from_pydantic_evals(report, dataset=dataset)
    if scenario == "name_shift" and has_stable_judge_keys(report):
        assert run.cases == from_pydantic_evals(report).cases
        assert_fixed_name_shift(run)
    else:
        assert run.cases == load(FIXTURES / f"{scenario}.json").cases


def test_scenario_a_fails_with_the_dataset() -> None:
    dataset, _, _ = make_fixtures.SCENARIOS["partial_coverage"]
    result = check_pydantic_evals(run_scenario("partial_coverage"), dataset=dataset)
    found = coverage(result.by_check("evaluator-coverage"))
    assert found["FlakyScore()"].severity == "FAIL"
    assert found["FlakyScore()"].message == "FlakyScore() scored 1/4 attached case-runs (25%)"
    assert result.verdict == "FAIL"


def test_scenario_d_passes_with_the_dataset() -> None:
    dataset, _, _ = make_fixtures.SCENARIOS["clean_run"]
    assert check_pydantic_evals(run_scenario("clean_run"), dataset=dataset).verdict == "PASS"


# --- case matching and identity -----------------------------------------------------


def test_unnamed_cases_match_by_position() -> None:
    # pydantic-evals reports an unnamed case as f"Case {i}" (1-based).
    cases: list[Case[str, str, None]] = [
        Case(inputs="x", evaluators=(IsInstance(type_name="str"),)),
        Case(inputs="x"),
    ]
    dataset = Dataset[str, str, None](name="d", cases=cases, evaluators=[Equals(value="x")])
    run = from_pydantic_evals(evaluate(dataset), dataset=dataset)
    assert [c.case_id for c in run.cases] == ["Case 1", "Case 2"]
    assert check(run).verdict == "PASS"


def test_unnamed_case_colliding_with_a_named_one_is_rejected() -> None:
    cases: list[Case[str, str, None]] = [Case(name="Case 2", inputs="x"), Case(inputs="x")]
    dataset = Dataset[str, str, None](name="d", cases=cases)
    with pytest.raises(LoadError, match="two cases are reported as 'Case 2'"):
        from_pydantic_evals(evaluate(scoped_dataset()), dataset=dataset)


def test_a_different_dataset_is_rejected() -> None:
    report = evaluate(scoped_dataset())
    other = Dataset[str, str, None](
        name="d", cases=[Case(name="c1", inputs="x"), Case(name="c9", inputs="x")]
    )
    with pytest.raises(LoadError, match=r"cases not in the report: \['c9'\]; not in the dataset"):
        from_pydantic_evals(report, dataset=other)


def test_a_result_from_an_unattached_evaluator_is_rejected() -> None:
    report = evaluate(scoped_dataset())
    # Same cases, but IsInstance is no longer attached to c1.
    cases = [Case(name=name, inputs="x") for name in ("c1", "c2", "c3", "c4")]
    unscoped = Dataset[str, str, None](name="d", cases=cases, evaluators=[Equals(value="x")])
    with pytest.raises(LoadError, match=r"result from IsInstance\('str'\), which the dataset"):
        from_pydantic_evals(report, dataset=unscoped)


def test_two_attached_evaluators_with_one_id_are_rejected() -> None:
    # Amendment 4 holds: a silent evaluator could not be told apart from its twin.
    dataset = Dataset[str, str, None](
        name="d", cases=[Case(name="short", inputs="x")], evaluators=[WhenLong(), WhenLong()]
    )
    with pytest.raises(LoadError, match="two evaluators with the same id 'WhenLong\\(\\)'"):
        from_pydantic_evals(evaluate(dataset), dataset=dataset)


def test_amendment_4_still_rejects_duplicate_ids_without_a_dataset() -> None:
    dataset = Dataset[str, str, None](
        name="d",
        cases=[Case(name="c1", inputs="x")],
        evaluators=[Equals(value="x"), Equals(value="x")],
    )
    with pytest.raises(LoadError, match="duplicate evaluator id"):
        from_pydantic_evals(evaluate(dataset))


def test_rejects_a_dataset_that_is_not_a_dataset() -> None:
    with pytest.raises(TypeError, match="expected a pydantic_evals Dataset"):
        from_pydantic_evals(evaluate(scoped_dataset()), dataset=[])  # type: ignore[arg-type]


# --- entry points and provenance ----------------------------------------------------


def test_load_accepts_an_in_memory_report_with_a_dataset() -> None:
    dataset = scoped_dataset()
    report = evaluate(dataset)
    assert load(report, dataset=dataset) == from_pydantic_evals(report, dataset=dataset)
    assert load(report).cases == from_pydantic_evals(report).cases
    assert check(load(report, dataset=dataset)).verdict == "PASS"
    assert check(load(report)).verdict == "FAIL"


def test_load_still_reads_files_and_refuses_a_dataset_for_them() -> None:
    path = FIXTURES / "clean_run.json"
    assert load(path).source == "pydantic-evals"
    assert load(str(path), format="pydantic-evals") == load(path)
    with pytest.raises(TypeError, match="dataset= needs an in-memory EvaluationReport"):
        load(path, dataset=scoped_dataset())


def test_load_refuses_another_format_for_an_in_memory_report() -> None:
    with pytest.raises(LoadError, match="in-memory report is a pydantic-evals report"):
        load(evaluate(scoped_dataset()), format="generic")


def test_provenance_is_not_serialized() -> None:
    dataset = scoped_dataset()
    aware = from_pydantic_evals(evaluate(dataset), dataset=dataset)
    plain = from_pydantic_evals(evaluate(dataset))
    assert set(aware.model_dump()) == set(plain.model_dump())
    assert "attachment" not in aware.model_dump_json()
    # A run rebuilt from its JSON is no longer dataset-aware: scope falls back to eligible.
    reloaded = EvalRun.model_validate_json(aware.model_dump_json())
    assert reloaded.cases == aware.cases
    assert (
        coverage(check(reloaded).by_check("evaluator-coverage"))["IsInstance('str')"].details[
            "coverage_scope"
        ]
        == "eligible"
    )


def test_baseline_scope_is_attached_only_when_both_runs_are_dataset_aware() -> None:
    dataset = scoped_dataset()
    report = evaluate(dataset)
    aware = from_pydantic_evals(report, dataset=dataset)
    plain = from_pydantic_evals(report)

    def comparability_scope(candidate: EvalRun, baseline: EvalRun, **config: Any) -> set[str]:
        # Run the comparison on a candidate with one dropped value to see its scope.
        result = check(candidate, CheckConfig(**config), baseline=baseline)
        return {
            f.details["coverage_scope"]
            for f in result.by_check("baseline-comparability")
            if f.details.get("kind") == "coverage"
        }

    damaged = aware.model_copy(
        update={
            "cases": [
                c.model_copy(update={"measurements": []}) if c.case_id == "c2" else c
                for c in aware.cases
            ]
        }
    )
    assert comparability_scope(damaged, aware) == set()  # c2 not attached: no drop
    damaged_plain = EvalRun.model_validate(damaged.model_dump())
    assert comparability_scope(damaged_plain, aware) == {"eligible"}
    assert comparability_scope(damaged, plain) == {"eligible"}
    assert comparability_scope(damaged, aware, coverage_scope="eligible") == {"eligible"}


def test_dataset_aware_candidate_against_a_plain_baseline() -> None:
    # The explicit null adds an id the plain run lacks: an evaluator-set WARN, and the
    # comparison falls back to "eligible" for both runs.
    dataset = silent_dataset()
    report = evaluate(dataset)
    result = check(
        from_pydantic_evals(report, dataset=dataset), baseline=from_pydantic_evals(report)
    )
    (evaluators,) = [
        f for f in result.by_check("baseline-comparability") if f.details["kind"] == "evaluators"
    ]
    assert evaluators.severity == "WARN"
    assert evaluators.message == "evaluators differ from the baseline: added WhenLong()"


def test_report_cases_carry_no_attachment_record() -> None:
    # Why the dataset is needed (verified on 2.61.0 and 2.71.0): a ReportCase has results
    # and failures, but nothing listing the evaluators that were attached to it. If a
    # future version adds such a field, this fails and the adapter should read it.
    import dataclasses

    from pydantic_evals.reporting import ReportCase

    assert [f.name for f in dataclasses.fields(ReportCase)] == [
        "name",
        "inputs",
        "metadata",
        "expected_output",
        "output",
        "metrics",
        "attributes",
        "scores",
        "labels",
        "assertions",
        "task_duration",
        "total_duration",
        "source_case_name",
        "trace_id",
        "span_id",
        "evaluator_failures",
    ]
