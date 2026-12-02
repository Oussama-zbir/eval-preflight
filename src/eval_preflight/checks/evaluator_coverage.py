"""Check 2: per evaluator id, the share of case-runs in the denominator with a value.

NaN and ±inf are not values: they do not count as covered, and any evaluator that
returned one gets its own "non-finite value" FAIL finding (SPEC §15, amendment 3).

The denominator depends on the coverage scope (SPEC §15, amendment 6): "eligible" is
every case-run whose task did not fail; "attached" keeps only those that carry a
measurement for the evaluator (a value, an error or an explicit null).
"""

from __future__ import annotations

from eval_preflight.checks._common import (
    CoverageScope,
    covers,
    denominator,
    evaluator_ids,
    is_non_finite,
    labeller,
    listed,
    measures,
    pct,
)
from eval_preflight.model import EvalRun
from eval_preflight.report import Finding, Severity

CHECK_ID = "evaluator-coverage"

ATTACHMENT_UNKNOWN = (
    "; the report does not record whether it was attached there — pass the dataset or use "
    "--coverage-scope attached if this evaluator is case-scoped"
)


def check_evaluator_coverage(
    run: EvalRun,
    *,
    min_coverage: float,
    scope: CoverageScope = "eligible",
    attachment_known: bool = False,
) -> list[Finding]:
    ids = evaluator_ids(run)
    if not ids:
        return [
            Finding(
                check=CHECK_ID,
                severity="FAIL",
                message="no evaluator produced a measurement on any case-run",
            )
        ]

    labels = labeller(run)
    findings = []
    what = "attached case-runs" if scope == "attached" else "case-runs"
    for evaluator_id in ids:
        cases = denominator(run, evaluator_id, scope)
        missed = [c for c in cases if not covers(c, evaluator_id)]
        uncovered = [labels[(c.case_id, c.run_index)] for c in missed]
        n, total = len(cases) - len(uncovered), len(cases)
        details = {
            "evaluator_id": evaluator_id,
            "covered": n,
            "eligible": total,
            "coverage": n / total if total else None,
            "threshold": min_coverage,
            "coverage_scope": scope,
            "uncovered_case_runs": uncovered,
        }
        severity: Severity
        if total == 0:
            message, severity = f"{evaluator_id} has no eligible {what}", "FAIL"
        else:
            message = f"{evaluator_id} scored {n}/{total} {what} ({pct(n, total)})"
            severity = "FAIL" if n / total < min_coverage else "PASS"
            # Only absent measurements leave attachment open: an error or an explicit null
            # says the evaluator was attached, and a dataset says where it was not.
            if not attachment_known and any(not measures(c, evaluator_id) for c in missed):
                message += ATTACHMENT_UNKNOWN
        findings.append(
            Finding(check=CHECK_ID, severity=severity, message=message, details=details)
        )

        non_finite = {
            labels[(c.case_id, c.run_index)]: [
                repr(m.value)
                for m in c.measurements
                if m.evaluator.id == evaluator_id and is_non_finite(m)
            ]
            for c in cases
        }
        non_finite = {label: values for label, values in non_finite.items() if values}
        if non_finite:
            values = list(dict.fromkeys(v for vs in non_finite.values() for v in vs))
            findings.append(
                Finding(
                    check=CHECK_ID,
                    severity="FAIL",
                    message=(
                        f"{evaluator_id} returned a non-finite value on "
                        f"{len(non_finite)}/{total} case-runs: {listed(values)}"
                    ),
                    details={
                        "kind": "non_finite",
                        "evaluator_id": evaluator_id,
                        "non_finite_case_runs": list(non_finite),
                        # Strings: NaN/inf are not valid JSON numbers.
                        "values": values,
                    },
                )
            )
    return findings
