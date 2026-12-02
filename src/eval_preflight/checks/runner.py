"""Run every check and collect the findings into a CheckResult."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from eval_preflight.adapters.pydantic_evals import from_pydantic_evals
from eval_preflight.checks._common import CoverageScope, attachment_known
from eval_preflight.checks.aggregation_consistency import check_aggregation_consistency
from eval_preflight.checks.baseline_comparability import check_baseline_comparability
from eval_preflight.checks.constant_output import check_constant_output
from eval_preflight.checks.evaluator_coverage import check_evaluator_coverage
from eval_preflight.checks.evaluator_errors import check_evaluator_errors
from eval_preflight.checks.name_collision import check_name_collision
from eval_preflight.checks.task_failures import check_task_failures
from eval_preflight.model import EvalRun
from eval_preflight.report import CheckResult

if TYPE_CHECKING:
    from pydantic_evals import Dataset
    from pydantic_evals.reporting import EvaluationReport


class CheckConfig(BaseModel):
    """Thresholds. Defaults are deliberately strict (SPEC.md §6)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    min_coverage: float = Field(default=1.0, ge=0.0, le=1.0, allow_inf_nan=False)
    max_evaluator_error_rate: float = Field(default=0.0, ge=0.0, le=1.0, allow_inf_nan=False)
    max_task_failure_rate: float = Field(default=0.0, ge=0.0, le=1.0, allow_inf_nan=False)
    aggregation_tolerance: float = Field(default=1e-9, ge=0.0, allow_inf_nan=False)
    strict_aggregation: bool = False
    min_cases_for_constant: int = Field(default=5, ge=2)
    require_same_cases: bool = False
    # Denominator of evaluator-coverage and of baseline coverage (SPEC §15, amendment 6).
    # When left unset, a dataset-aware run uses "attached"; set it to force either scope.
    coverage_scope: CoverageScope = "eligible"

    def effective_coverage_scope(self, *runs: EvalRun) -> CoverageScope:
        """The scope set explicitly, else "attached" when every run is dataset-aware,
        else "eligible". With a baseline, both runs get the same scope."""
        if "coverage_scope" in self.model_fields_set:
            return self.coverage_scope
        if runs and all(attachment_known(r) for r in runs):
            return "attached"
        return "eligible"


def check(
    run: EvalRun, config: CheckConfig | None = None, *, baseline: EvalRun | None = None
) -> CheckResult:
    """Run every check; baseline-comparability runs only when a baseline is given."""
    config = config or CheckConfig()
    findings = [
        *check_task_failures(run, max_rate=config.max_task_failure_rate),
        *check_evaluator_coverage(
            run,
            min_coverage=config.min_coverage,
            scope=config.effective_coverage_scope(run),
            attachment_known=attachment_known(run),
        ),
        *check_evaluator_errors(run, max_rate=config.max_evaluator_error_rate),
        *check_name_collision(run),
        *check_aggregation_consistency(
            run, tolerance=config.aggregation_tolerance, strict=config.strict_aggregation
        ),
        *check_constant_output(run, min_cases=config.min_cases_for_constant),
    ]
    if baseline is not None:
        findings += check_baseline_comparability(
            run,
            baseline,
            require_same_cases=config.require_same_cases,
            scope=config.effective_coverage_scope(run, baseline),
        )
    return CheckResult(run=run, findings=findings, baseline=baseline)


def check_pydantic_evals(
    report: EvaluationReport[Any, Any, Any],
    config: CheckConfig | None = None,
    *,
    baseline: EvaluationReport[Any, Any, Any] | EvalRun | None = None,
    dataset: Dataset[Any, Any, Any] | None = None,
) -> CheckResult:
    """Check an in-memory pydantic-evals report; reported aggregates come from averages().

    With the Dataset that produced the report, attachment is known and coverage defaults
    to the "attached" scope. baseline may be another report or an already loaded EvalRun;
    for a dataset-aware baseline pass load(baseline_report, dataset=baseline_dataset).
    """
    if baseline is not None and not isinstance(baseline, EvalRun):
        baseline = from_pydantic_evals(baseline)
    return check(from_pydantic_evals(report, dataset=dataset), config, baseline=baseline)
