# Checks

Every check returns findings with a severity (`PASS`, `WARN`, `FAIL`), a one-line message and
structured `details`. The overall verdict is `FAIL` if any finding fails, `WARN` if only warnings,
else `PASS`. Defaults are deliberately strict.

Terms: a **case-run** is the pair `(case_id, run_index)`. An **eligible** case-run is one whose
task did not fail. An evaluator is **attached** to a case-run that carries a measurement for it:
a value, an error, or an explicit `null` ([input format](input-format.md#attachment)). Evaluator
identity is the evaluator **id**, never its display name. When a run has repeats, case-runs are
labelled `case_id[run_index]`; otherwise just `case_id`.

All seven checks of [SPEC.md](../SPEC.md) §6 are implemented: 1–4 since 0.0.1, 5–6 since
0.0.2, 7 since 0.0.3. Check 7 runs only with `--baseline`.

## 1. `task-failures`

**Detects** case-runs where the task under test raised (`task_error` is set).

**Why it matters.** A failed task produces no measurements, so every evaluator average silently
ignores it. The headline score then describes a subset of the dataset.

**Default.** FAIL if the failure rate is above `--max-task-failure-rate` (0.0). A rate equal to the
threshold passes. The message always reports `n/N` over all case-runs. A run with no case-runs at
all fails: there is nothing to trust.

```
PASS  task-failures           0/4
FAIL  task-failures           1/4 case-runs (25%) raised: TimeoutError: model took too long
```

`details`: `failed`, `total`, `rate`, `threshold`, `failed_case_runs`, `most_common_error`.

## 2. `evaluator-coverage`

**Detects**, per evaluator id, how many eligible case-runs it produced a value for, and any
non-finite values. `0`, `0.0` and `false` are values; `null` (or no measurement at all) is
missing, and so are `NaN`, `Infinity` and `-Infinity`.

**Why it matters.** In pydantic-evals, a judge that scores 1 case of 4 and raises on the rest
reports the same average as one that scored all 4
([pydantic/pydantic-ai#7928](https://github.com/pydantic/pydantic-ai/issues/7928)). A threshold
gate then passes on evidence that does not exist.

**Default.** FAIL for any evaluator whose coverage is below `--min-coverage` (1.0); coverage equal
to the threshold passes. One finding per evaluator, always with `n/N (pct)`. Percentages are
truncated, never rounded up, so a partial count never reads `100%`. An evaluator with no eligible
case-runs fails, and so does a run in which no evaluator measured anything.

```
FAIL  evaluator-coverage      Judge(rubric='strict') scored 1/4 case-runs (25%)
PASS  evaluator-coverage      Judge(rubric='lenient') scored 4/4 case-runs (100%)
```

`details`: `evaluator_id`, `covered`, `eligible` (the denominator under the scope in use),
`coverage`, `threshold`, `coverage_scope`, `uncovered_case_runs`.

**Coverage scope** ([SPEC.md](../SPEC.md) §15, amendment 6). `--coverage-scope` (Python:
`CheckConfig(coverage_scope=...)`) picks the denominator:

| Scope | Denominator per evaluator | Use when |
|---|---|---|
| `eligible` (default) | every eligible case-run | every evaluator should run on every case |
| `attached` | eligible case-runs with a measurement for the evaluator: a value, an error or an explicit `null` | some evaluators are case-scoped |

The numerator is the same in both: case-runs with a finite value. Errors, explicit nulls and
non-finite values count in the `attached` denominator and stay uncovered, so a judge that raised
on 3 of 4 cases fails under both scopes (golden scenario A, `tests/test_coverage_scope.py`).
Failed tasks are excluded under both. The non-finite finding and the threshold work the same way.
Under `attached` the message says `attached case-runs`:

```
FAIL  evaluator-coverage      IsInstance('str') scored 1/4 case-runs (25%); the report does not record whether it was attached there — pass the dataset or use --coverage-scope attached if this evaluator is case-scoped
PASS  evaluator-coverage      IsInstance('str') scored 1/1 attached case-runs (100%)
```

The first line is `eligible` on a pydantic-evals report in which `IsInstance` was attached to one
case of four (`Case(evaluators=...)`). The hint is appended, whatever the severity, when at least
one uncovered case-run has no measurement for the evaluator at all, so the input cannot say
whether the evaluator ran there. It is not appended when every uncovered case-run has an error or
an explicit null, nor under `attached`, nor when attachment came from a dataset.

With a pydantic-evals `Dataset` (`check_pydantic_evals(report, dataset=dataset)` or
`load(report, dataset=dataset)`), attachment is known: an attached evaluator that produced nothing
becomes an explicit null, and the scope defaults to `attached`. An explicitly set scope always
wins, including `eligible` ([input format](input-format.md#dataset-aware-loading)).

**The trade-off.** Without a record of attachment, `attached` cannot tell "not attached here" from
"attached, produced nothing, and the framework kept no trace". In pydantic-evals an evaluator
that returns `{}` leaves no trace: no result and no failure. So under `attached` without the
dataset, an evaluator that silently returned `{}` on 9 cases of 10 passes on the one case it
reported. `eligible` fails it, and so does `attached` with the dataset, which turns the `{}` into an
explicit null under the evaluator's own id (`tests/test_adapter_pydantic_evals_dataset.py`;
[docs/dogfood.md](dogfood.md), finding 2). Prefer the dataset over `--coverage-scope attached` when
you have it.

**What the scope cannot see.** One output of a multi-output evaluator that is missing while the
evaluator returned other outputs on that case-run is not attached for that output id under
`attached`, with or without the dataset: the dataset says the evaluator was attached, not which
outputs it returns. Golden scenario C (four outputs, each on one case of two) therefore fails
coverage under `eligible` and passes under `attached`. Use `eligible` if every output must appear
on every case.

**Non-finite values** ([SPEC.md](../SPEC.md) §15, amendment 3). A NaN or infinite score is a
broken number, not evidence: averaged in, it turns every mean into NaN. Python's `json` module
reads the `NaN` and `Infinity` literals, so a generic file can carry them. pydantic-evals 2.61.0
rejects non-finite evaluator outputs itself, so its reports should never contain one. An
evaluator that returned one on any eligible case-run gets a second finding, always FAIL with no
threshold, so a relaxed `--min-coverage` cannot hide it. The values are excluded from
`aggregation-consistency`.

```
FAIL  evaluator-coverage      e returned a non-finite value on 1/2 case-runs: nan
```

`details`: `kind: "non_finite"`, `evaluator_id`, `non_finite_case_runs`, `values` (as strings,
since NaN is not valid JSON).

## 3. `evaluator-errors`

**Detects**, per evaluator id, eligible case-runs where the evaluator reported an `error`.

**Why it matters.** An evaluator error is not a low score. Coverage tells you a value is missing;
this check tells you why, and how often.

**Default.** FAIL if the error rate is above `--max-evaluator-error-rate` (0.0); equal passes. The
message names the most common error message (ties go to the first seen).

```
FAIL  evaluator-errors        Judge(rubric='strict') errored on 3/4: RuntimeError: judge quota exhausted
```

`details`: `evaluator_id`, `errored`, `eligible`, `rate`, `threshold`, `errored_case_runs`,
`error_counts`, `most_common_error`.

## 4. `name-collision`

**Detects** display names that do not map one-to-one onto evaluator ids, across the whole run:

- (a) one display name carries values from two or more evaluator ids;
- (b) one evaluator id reports values under two or more display names.

Only measurements that carry a value count. A failed evaluator keeps its display name, but nothing
was filed under it, so it cannot shift a score.

**Why it matters.** In pydantic-evals through 2.84.0, evaluators with the same default name get suffixes
(`_2`, `_3`) per case, counting only evaluators that succeeded. When the first one fails
on a case, the second one's value is stored under the first one's name
([pydantic/pydantic-ai#10636](https://github.com/pydantic/pydantic-ai/issues/10636)). The average
for `"Judge"` then mixes two different judges. With the upstream fix in
[#20422](https://github.com/pydantic/pydantic-ai/pull/20422), the lenient score stays under
`Judge_2`. The strict judge still fails coverage (1/4) and errors on 3/4 case-runs.

**Default.** Always FAIL; there is no threshold. One finding per ambiguous name or id, showing the
mapping. Case lists longer than five are truncated in the message (`(+N more)`) but complete in
`details.mapping`.

```
FAIL  name-collision          "Judge" → Judge(rubric='strict') on c1; Judge(rubric='lenient') on c2, c3, c4
FAIL  name-collision          Judge(rubric='lenient') → "Judge_2" on c1; "Judge" on c2, c3, c4
```

`details`: `kind` (`display_name_to_ids` or `id_to_display_names`), `display_name` or
`evaluator_id`, `mapping`.

## 5. `aggregation-consistency`

**Detects** two problems with averages:

- the two common estimators disagree. Over the numeric values of eligible case-runs, the
  **pooled mean** averages every value; the **mean of per-case means** averages within each
  `case_id` (across repeats) first. They differ when cases contribute unequal numbers of values:
  repeats where some runs lost a value, or cases with different numbers of assertions. Checked per
  evaluator id (`score` and `assertion` kinds; `label` is not numeric) and for all assertions as a
  group, since frameworks report a single assertion pass rate;
- a reported headline number (`reported_aggregates`) cannot be reproduced from the raw results by
  either estimator.

Booleans count as 1 and 0. Errored, missing and non-finite (NaN, ±inf) values are excluded from
both estimators, which is
exactly why coverage (check 2) matters: an average can be reproducible and still describe one case
of four.

**Why it matters.** pydantic-evals averages a single run by pooling every value under a display
name, and the pass rate of all assertions together; for repeated runs, `averages()` averages each
case's own summary instead (`ReportCaseAggregate.average` and `EvaluationReport.averages` in
`pydantic_evals/reporting/__init__.py`). The same data can therefore produce different headline
numbers depending on whether `repeat` was set. In SPEC scenario C, case `a` has one passing
assertion and case `b` three failing ones, repeated twice: pooled 2/8 = 0.25, mean of per-case
means 0.5.

**Default.** WARN per evaluator (or the assertion group) when the estimators differ by more than
`--aggregation-tolerance` (1e-9, used as both relative and absolute tolerance); `--strict-aggregation`
makes it a FAIL. For each reported aggregate, keyed by display name (`assertions` falls back to
the assertion group when no evaluator has that display name): PASS stating which estimator
reproduces it and from how many of the eligible cases; FAIL when it matches neither; WARN when
no numeric values were filed under that name, because there is nothing to check it against
([SPEC.md](../SPEC.md) §15, amendment 2). A
run with no numeric values produces no findings.

```
WARN  aggregation-consistency all assertions: pooled mean 0.25 vs mean of per-case means 0.5
PASS  aggregation-consistency reported "assertions" = 0.5 reproduced as the mean of per-case means from 2 of 2 cases (pooled mean: 0.25)
PASS  aggregation-consistency reported "FlakyScore" = 1 reproduced from 1 of 4 cases
FAIL  aggregation-consistency reported "e" = 0.9 matches neither pooled mean 0.5 nor mean of per-case means 0.5
```

`details` for estimator findings: `evaluator_id` (or `group: "assertions"`), `pooled`,
`mean_of_cases`, `values`, `cases`, `tolerance`. For reported aggregates: `reported_key`,
`reported`, `pooled`, `mean_of_cases`, `reproduced_by` (`pooled`, `mean_of_cases`, `both` or
`null`), `cases_with_values`, `eligible_cases`, `tolerance`.

## 6. `constant-output`

**Detects** a score or label evaluator that returned the identical value on every eligible
case-run where it produced a finite value, over at least `--min-cases-for-constant` (5) such
case-runs. Values compare numerically, so `1` and `1.0` are the same score.

**Why it matters.** A judge that returns `1.0` for every case is usually stuck (a parsing fallback,
a cached response, a rubric that cannot fail) rather than reporting a perfect model. The average
looks great and carries no information.

**Default.** WARN, one finding per constant evaluator; a single PASS finding when none is
constant (including runs too small to judge). Two choices made by the spec author
([SPEC.md](../SPEC.md) §15):

- assertions are exempt: an assertion that passes on every case is the goal of a test suite, and
  warning on it would make `--warnings-as-errors` unusable for passing runs;
- only case-runs with a finite value count, so gaps (errors, missing values) do not disable the
  check. Those gaps are already reported by `evaluator-coverage` and `evaluator-errors`.

`--min-cases-for-constant` must be at least 2.

```
WARN  constant-output         Judge(rubric='lenient') returned 1.0 on all 6 case-runs
WARN  constant-output         Judge(rubric='lenient') returned 1.0 on all 5 case-runs with a value (of 7 eligible)
PASS  constant-output         no score or label evaluator returned a single value on ≥5 case-runs
```

`details` (WARN): `evaluator_id`, `value` (its `repr`), `case_runs_with_value`, `eligible`,
`min_cases`. (PASS): `min_cases`.

## 7. `baseline-comparability` (only with `--baseline`)

**Detects** whether a candidate run can be compared with a baseline run at all:

- cases added or removed (`case_id` sets differ);
- evaluators added or removed (evaluator id sets differ);
- an evaluator present in both whose coverage is lower in the candidate. Coverage is computed as
  in check 2 (finite values over the scope's denominator) and compared as exact fractions, so 3/4
  and 6/8 are equal. A candidate with no case-runs in the denominator has coverage 0. Both runs
  use one scope: the one set explicitly; else `attached` when both runs were loaded with their
  datasets; else `eligible`. So a dataset-aware candidate compared with a plain baseline is
  compared under `eligible`, even though its own `evaluator-coverage` uses `attached`;
- a case whose number of case-runs (repeats, including failed ones) differs.

**Why it matters.** "The score went from 0.71 to 0.78" is only a statement about the model if
both runs measured the same thing with the same amount of evidence. A dropped hard case, a judge
that silently stopped scoring a third of the cases, or a different `repeat` all move the number
without any change in quality. Statistical comparisons (`evaltrust`, `limen-eval`) assume this
has already been checked.

**Default.** WARN for case and evaluator set differences (FAIL with `--require-same-cases`);
FAIL, per evaluator, when candidate coverage is lower than baseline coverage; WARN on repeat-count
differences. A single PASS when the runs are comparable. `--format` applies to both files.

```
WARN  baseline-comparability  cases differ from the baseline: removed c4
FAIL  baseline-comparability  Relevance() coverage dropped from 4/4 (100%) in the baseline to 2/3 (66.6%)
WARN  baseline-comparability  repeat counts differ from the baseline: a 1 → 2, b 1 → 2
```

`details`: `kind` (`cases`, `evaluators`, `coverage` or `repeats`); `added`/`removed` for set
differences; `evaluator_id`, `baseline_covered`, `baseline_eligible`, `covered`, `eligible`,
`coverage_scope` for coverage; `counts` (`case_id → [baseline, candidate]`) for repeats.

The scope can change the verdict. A candidate that measured an evaluator on fewer cases without
losing a result (`e` on c1 only, versus c1 and c2 in the baseline) has dropped from 2/2 to 1/2
under `eligible` and is 1/1 against 2/2 under `attached`, which is no drop. A dataset-aware
candidate also has explicit-null ids (e.g. `ValidateTimeRange()`) that a plain baseline lacks,
which shows up as an evaluator-set WARN; compare like with like.

Python: `check(run, config, baseline=baseline_run)`, or
`check_pydantic_evals(report, baseline=other_report_or_run)`.
