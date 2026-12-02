# Backlog

Ideas outside the current milestone, one line each. Not implemented unless asked.

## Seeded from SPEC.md §14

- Inspect AI `.eval`/`.json` log adapter; deepeval, ragas, LangSmith export adapters.
- `eval-preflight explain <check>` command.
- Per-slice coverage (by metadata key).
- Emit an OpenTelemetry/Logfire attribute set with the verdict.
- Pre-commit hook and a pytest plugin (`assert_integrity(report)`).
- Upstream contributions: pydantic-evals coverage counts (#7928) and name-collision fix (#10636).

## Open

- Validate that `kind` matches the value type (e.g. `assertion` with `0.7`).
- Option to show full case lists instead of truncating at five in terminal output.
- Optional `--source-version` flag for JSON reports, which do not record the producing version.
- promptfoo: multi-prompt/provider exports (needs a decision on whether case ids include the provider).
- promptfoo: a throwing or `undefined`-returning `javascript` assertion is an unflagged FAIL (verified in 0.125.1,
  docs/research-notes.md); its only marker is the reason prefix `Custom function threw error:`. Detect it only if asked.
- Coverage of named outputs: under `--coverage-scope attached`, an output missing while its evaluator returned
  other outputs on that case-run is not counted against it, even with the dataset (which outputs an evaluator
  returns is not recorded anywhere). Scenario C passes coverage under `attached` for this reason.
- Dataset-aware loading of a JSON pydantic-evals report (`load(path, dataset=...)` is refused; only in-memory
  reports take a dataset).
- The attachment-unknown coverage hint names "pass the dataset", which only applies to pydantic-evals; generic
  and promptfoo inputs get the same text.
- promptfoo: check named-score sums (`prompts[].metrics.namedScores`) as reported aggregates.
- constant-output: a run alternating `0.0` and `False` can print "returned False"; wording only.
- aggregation-consistency: on task failures, "matches neither estimator" could say that values from failed case-runs were excluded.

## Resolved (SPEC.md §15, 2026-10-29)

- NaN/inf values: promoted into M2 as a FAIL "non-finite value" finding in evaluator-coverage, excluded from aggregation.
- Multi-output evaluators: each named output gets its own id `f"{source_id}[{key}]"`, so name-collision (b) does not fire.
- Scenario C: restated; coverage FAIL per output id is the expected finding, name-collision must not fire.
- In-memory `EvaluationReport` path: part of M2, behind the optional `pydantic-evals` extra; Python floor raised to 3.11.
- A reported aggregate with no numeric values under its name is WARN ("cannot be checked"), confirmed.
- Evaluator id format: `Name(key=repr(value), ...)` with sorted keys; positional rendering when pydantic-evals drops the field name.

## Resolved (SPEC.md §15, amendment 6, 2026-12-02)

- Coverage on case-scoped evaluators (docs/dogfood.md, finding 2): attachment is measurement presence;
  `--coverage-scope {eligible,attached}` (default `eligible`); pydantic-evals in-memory reports take the
  `dataset` and default to `attached`; an attachment-unknown hint on coverage gaps with no measurement.
