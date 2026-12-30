import json
import subprocess
import sys
from pathlib import Path

import pytest

from eval_preflight.cli import main

FIXTURES = Path(__file__).parent / "fixtures"


def row(severity: str, check_id: str, message: str) -> str:
    return f"{severity}  {check_id:<24}{message}"


def run_cli(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(["check", *args])
    out, err = capsys.readouterr()
    return code, out, err


def test_fixture_b_prints_name_collision_mapping_and_exits_1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, _ = run_cli(capsys, str(FIXTURES / "name_shift.json"))
    assert code == 1
    mapping = "\"Judge\" → Judge(rubric='strict') on c1; Judge(rubric='lenient') on c2, c3, c4"
    assert row("FAIL", "name-collision", mapping) in out
    assert "Verdict: FAIL" in out


def test_fixture_d_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(capsys, str(FIXTURES / "clean_run.json"))
    assert code == 0
    assert out.splitlines()[0] == "eval-preflight  clean_run · 4 cases · generic"
    assert "Verdict: PASS" in out
    assert "FAIL " not in out


def test_fixture_a_output(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(capsys, str(FIXTURES / "partial_coverage.json"))
    assert code == 1
    assert row("FAIL", "evaluator-coverage", "FlakyScore() scored 1/4 case-runs (25%)") in out
    assert row("PASS", "evaluator-coverage", "AlwaysScores() scored 4/4 case-runs (100%)") in out
    assert row("PASS", "task-failures", "0/4") in out
    assert out.rstrip().endswith("Verdict: FAIL (2 failures, 0 warnings)")


def test_header_counts_case_runs_when_repeated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "rep.jsonl"
    rows = [{"case_id": c, "run_index": i} for c in ("a", "b") for i in (0, 1)]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    _, out, _ = run_cli(capsys, str(path), "--min-coverage", "0")
    assert out.splitlines()[0] == "eval-preflight  rep · 2 cases · 4 case-runs · generic"


def test_thresholds_are_passed_through(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, _ = run_cli(
        capsys,
        str(FIXTURES / "partial_coverage.json"),
        "--min-coverage",
        "0.25",
        "--max-evaluator-error-rate",
        "0.75",
    )
    assert code == 0


def test_task_failure_threshold_is_passed_through(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "r.jsonl"
    rows = [
        {
            "case_id": "c1",
            "measurements": [
                {"evaluator_id": "e", "display_name": "e", "kind": "score", "value": 1.0}
            ],
        },
        {"case_id": "c2", "task_error": "boom"},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert run_cli(capsys, str(path))[0] == 1
    assert run_cli(capsys, str(path), "--max-task-failure-rate", "0.5")[0] == 0


def test_quiet_hides_pass_findings(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(capsys, str(FIXTURES / "partial_coverage.json"), "--quiet")
    assert code == 1
    assert "PASS " not in out
    assert "FAIL  evaluator-coverage" in out
    assert "eval-preflight  " not in out
    assert "Verdict: FAIL" in out


def test_quiet_clean_run_prints_only_verdict(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(capsys, str(FIXTURES / "clean_run.json"), "--quiet")
    assert code == 0
    assert out.strip() == "Verdict: PASS (0 failures, 0 warnings)"


def test_warnings_as_errors_without_warnings_still_passes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, _, _ = run_cli(capsys, str(FIXTURES / "clean_run.json"), "--warnings-as-errors")
    assert code == 0


def _repeat_divergence(tmp_path: Path) -> Path:
    # Case "a" scored on both repeats, "b" only on one: pooled 2/3, mean of per-case means 0.5.
    rows = [
        {"case_id": "a", "run_index": i, "measurements": [measurement(1.0)]} for i in (0, 1)
    ] + [
        {"case_id": "b", "run_index": 0, "measurements": [measurement(0.0)]},
        {"case_id": "b", "run_index": 1, "measurements": [measurement(None)]},
    ]
    path = tmp_path / "rep.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def measurement(value: float | None) -> dict[str, object]:
    return {"evaluator_id": "e", "display_name": "e", "kind": "score", "value": value}


def test_aggregation_divergence_warns_and_strict_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _repeat_divergence(tmp_path)
    message = "e: pooled mean 0.666667 vs mean of per-case means 0.5"

    code, out, _ = run_cli(capsys, str(path), "--min-coverage", "0.5")
    assert code == 0
    assert row("WARN", "aggregation-consistency", message) in out

    code, out, _ = run_cli(capsys, str(path), "--min-coverage", "0.5", "--strict-aggregation")
    assert code == 1
    assert row("FAIL", "aggregation-consistency", message) in out

    tolerance = ["--min-coverage", "0.5", "--aggregation-tolerance", "0.2"]
    code, out, _ = run_cli(capsys, str(path), *tolerance, "--strict-aggregation")
    assert code == 0
    assert "WARN " not in out


def test_explicit_generic_format(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, _ = run_cli(capsys, str(FIXTURES / "clean_run.json"), "--format", "generic")
    assert code == 0


def test_missing_file_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run_cli(capsys, str(tmp_path / "nope.json"))
    assert code == 2
    assert out == ""
    assert "cannot read" in err


@pytest.mark.parametrize("format", ["auto", "generic", "pydantic-evals"])
@pytest.mark.parametrize(
    "content",
    [
        "[" * 100_000 + "]" * 100_000,
        '{"case_id": "c1", "x": ' + "[" * 100_000 + "]" * 100_000 + "}",
    ],
    ids=["document", "jsonl-row"],
)
def test_json_nested_too_deeply_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], format: str, content: str
) -> None:
    path = tmp_path / "deep.json"
    path.write_text(content)
    code, out, err = run_cli(capsys, str(path), "--format", format)
    assert code == 2
    assert out == ""
    assert "nested too deeply" in err


def _measurement(evaluator_id: str, kind: str, value: object) -> dict[str, object]:
    return {
        "evaluator_id": evaluator_id,
        "display_name": evaluator_id,
        "kind": kind,
        "value": value,
    }


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        (
            [{"case_id": "c1", "measurements": [_measurement("e", "score", 1.0)] * 2}],
            "duplicate evaluator id 'e' in case-run ('c1', 0)",
        ),
        (
            [
                {"case_id": "c1", "measurements": [_measurement("e", "score", 1.0)]},
                {"case_id": "c2", "measurements": [_measurement("e", "assertion", True)]},
            ],
            "evaluator id 'e' has conflicting kinds",
        ),
        (
            [
                {"case_id": "c1", "measurements": [_measurement("e", "score", 1.0)]},
                {
                    "case_id": "c2",
                    "measurements": [{**_measurement("e", "score", 0.0), "error": "timeout"}],
                },
            ],
            "measurement for evaluator 'e' in case-run ('c2', 0) has both a value and an error",
        ),
    ],
    ids=["duplicate-id", "conflicting-kinds", "value-and-error"],
)
@pytest.mark.parametrize("as_baseline", [False, True], ids=["results", "baseline"])
def test_invalid_runs_exit_2_with_a_load_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    rows: list[dict[str, object]],
    message: str,
    as_baseline: bool,
) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    clean = str(FIXTURES / "clean_run.json")
    args = [clean, "--baseline", str(path)] if as_baseline else [str(path)]
    code, out, err = run_cli(capsys, *args, "--json")
    assert code == 2
    assert out == ""
    assert err.startswith("eval-preflight: error: ")
    assert "Traceback" not in err
    assert message in err
    assert ("baseline:" in err) is as_baseline


@pytest.mark.parametrize(
    "args",
    [
        ["--format", "csv"],
        ["--min-coverage", "1.5"],
        ["--max-evaluator-error-rate", "-0.1"],
        ["--max-task-failure-rate", "nan"],
        ["--min-coverage", "abc"],
        ["--min-cases-for-constant", "1"],
        ["--min-cases-for-constant", "2.5"],
        ["--aggregation-tolerance", "-1e-9"],
        ["--aggregation-tolerance", "inf"],
        ["--aggregation-tolerance", "abc"],
        ["--no-such-flag"],
    ],
)
def test_bad_flags_exit_2(capsys: pytest.CaptureFixture[str], args: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["check", str(FIXTURES / "clean_run.json"), *args])
    assert exc.value.code == 2


def test_missing_command_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2


def test_console_script_entry_point() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "eval_preflight", "check", str(FIXTURES / "name_shift.json")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "name-collision" in proc.stdout


def test_nan_in_generic_input_fails_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Python's json module reads the NaN literal; it must not count as a score.
    path = tmp_path / "r.jsonl"
    meas = '{"evaluator_id": "e", "display_name": "e", "kind": "score", "value": %s}'
    path.write_text(
        f'{{"case_id": "c1", "measurements": [{meas % "0.5"}]}}\n'
        f'{{"case_id": "c2", "measurements": [{meas % "NaN"}]}}\n'
    )
    code, out, _ = run_cli(capsys, str(path))
    assert code == 1
    assert (
        row("FAIL", "evaluator-coverage", "e returned a non-finite value on 1/2 case-runs: nan")
        in out
    )
    assert row("PASS", "aggregation-consistency", "e: pooled = mean of per-case means = 0.5") in out


def test_min_cases_for_constant_is_passed_through(capsys: pytest.CaptureFixture[str]) -> None:
    # AlwaysScores returns 0.5 on all 4 case-runs: below the default of 5, a WARN at 4.
    path = str(FIXTURES / "partial_coverage.json")
    _, out, _ = run_cli(capsys, path)
    assert "WARN  constant-output" not in out
    _, out, _ = run_cli(capsys, path, "--min-cases-for-constant", "4")
    assert row("WARN", "constant-output", "AlwaysScores() returned 0.5 on all 4 case-runs") in out


@pytest.mark.parametrize(
    ("fixture", "code", "verdict"),
    [("clean_run.json", 0, "PASS"), ("name_shift.json", 1, "FAIL")],
)
def test_json_prints_only_the_machine_readable_report(
    capsys: pytest.CaptureFixture[str], fixture: str, code: int, verdict: str
) -> None:
    got, out, err = run_cli(capsys, str(FIXTURES / fixture), "--json")
    assert got == code
    assert err == ""
    document = json.loads(out)  # the whole of stdout is one JSON document
    assert set(document) == {"verdict", "run", "findings"}
    assert document["verdict"] == verdict
    assert all(set(f) == {"check", "severity", "message", "details"} for f in document["findings"])


def test_json_includes_pass_findings_even_with_quiet(capsys: pytest.CaptureFixture[str]) -> None:
    _, out, _ = run_cli(capsys, str(FIXTURES / "clean_run.json"), "--json", "--quiet")
    assert {f["severity"] for f in json.loads(out)["findings"]} == {"PASS"}


def test_json_usage_error_keeps_stdout_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run_cli(capsys, str(tmp_path / "missing.json"), "--json")
    assert (code, out) == (2, "")
    assert "cannot read" in err


BASELINE = FIXTURES / "pydantic_evals" / "clean_run.json"
CANDIDATE = FIXTURES / "pydantic_evals" / "baseline_candidate.json"


def test_baseline_scenario_e(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(capsys, str(CANDIDATE), "--baseline", str(BASELINE))
    assert code == 1
    assert out.splitlines()[0] == (
        "eval-preflight  baseline_candidate · 3 cases · pydantic-evals · baseline clean_run"
    )
    assert (
        row("WARN", "baseline-comparability", "cases differ from the baseline: removed c4") in out
    )


def test_require_same_cases_fails_on_removed_case(capsys: pytest.CaptureFixture[str]) -> None:
    _, out, _ = run_cli(capsys, str(CANDIDATE), "--baseline", str(BASELINE), "--require-same-cases")
    assert (
        row("FAIL", "baseline-comparability", "cases differ from the baseline: removed c4") in out
    )


def test_baseline_against_itself_passes(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(capsys, str(BASELINE), "--baseline", str(BASELINE), "--json")
    document = json.loads(out)
    assert code == 0
    assert document["run"]["baseline"]["name"] == "clean_run"
    assert [
        f["severity"] for f in document["findings"] if f["check"] == "baseline-comparability"
    ] == ["PASS"]


def test_unreadable_baseline_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run_cli(capsys, str(BASELINE), "--baseline", str(tmp_path / "nope.json"))
    assert (code, out) == (2, "")
    assert err.startswith("eval-preflight: error: baseline: cannot read")


def test_huge_finite_scores_are_checked_not_crashed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [{"case_id": c, "measurements": [measurement(1e308)]} for c in ("c1", "c2")]
    path = tmp_path / "huge.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    code, out, _ = run_cli(capsys, str(path))
    assert code == 0
    message = "e: pooled = mean of per-case means = 1e+308"
    assert row("PASS", "aggregation-consistency", message) in out
