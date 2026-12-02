"""pydantic-evals adapter (SPEC.md §7.2): a JSON report or an in-memory EvaluationReport.

The JSON input is what `TypeAdapter(EvaluationReport).dump_json(report, by_alias=True)`
writes. Parsing reads only the fields the mapping needs and ignores the rest
(inputs, outputs, durations, stack traces), so pydantic-evals is not required.
The in-memory path (`from_pydantic_evals`) needs the optional `pydantic-evals` extra; it
builds the same document from the report's attributes and adds what only the live
report knows: `report.averages()` and the installed version.

Evaluator identity comes from each result's `source` (the evaluator's class name
and serialization arguments), never from the dict key it is filed under: the key
is the display name that pydantic-evals deduplicates per case (#10636). An
evaluator that returns a dict of named outputs yields one id per output name.

A report records results, not which evaluators were attached to which case. Given the
Dataset that produced it (SPEC §15, amendment 6), the in-memory path matches each
case-run to its dataset case, and an attached evaluator that produced neither a result
nor a failure there becomes an explicit null measurement. Absent measurements then mean
"not attached", and the run is marked dataset-aware (outside the serialized model).
"""

from __future__ import annotations

import importlib.metadata
import json
import re
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError
from pydantic_core import to_jsonable_python

from eval_preflight.adapters import LoadError, loads_json
from eval_preflight.model import CaseResult, EvalRun, EvaluatorRef, Kind, Measurement

if TYPE_CHECKING:
    from pydantic_evals import Dataset
    from pydantic_evals.evaluators.spec import EvaluatorSpec
    from pydantic_evals.reporting import EvaluationReport

SOURCE = "pydantic-evals"
_REPEAT_SUFFIX = re.compile(r" \[(\d+)/(\d+)\]$")
_SECTIONS: tuple[tuple[str, Kind], ...] = (
    ("scores", "score"),
    ("assertions", "assertion"),
    ("labels", "label"),
)


class _Source(BaseModel):
    name: str
    arguments: list[Any] | dict[str, Any] | None = None


class _Result(BaseModel):
    name: str
    value: float | bool | str
    source: _Source | None = None


class _EvaluatorFailure(BaseModel):
    name: str
    error_message: str
    error_type: str | None = None
    source: _Source | None = None


class _Case(BaseModel):
    name: str
    source_case_name: str | None = None
    scores: dict[str, _Result] = {}
    assertions: dict[str, _Result] = {}
    labels: dict[str, _Result] = {}
    evaluator_failures: list[_EvaluatorFailure] = []


class _Failure(BaseModel):
    name: str
    source_case_name: str | None = None
    error_message: str


class _Attached(BaseModel):
    """One evaluator attached to a dataset case: its spec and the name it reports under."""

    source: _Source
    name: str


class _Report(BaseModel):
    name: str
    dataset_name: str | None = None
    cases: list[_Case]
    failures: list[_Failure] = []


def looks_pydantic_evals(document: object) -> bool:
    """A JSON object with the report's `cases` and `failures` lists and no generic source."""
    return (
        isinstance(document, dict)
        and document.get("source") != "generic"
        and isinstance(document.get("cases"), list)
        and isinstance(document.get("failures"), list)
    )


def evaluator_id(source: _Source, output_name: str) -> str:
    """Canonical identity: `Name(key=repr(value), ...)` with sorted keys (SPEC §7.2).

    pydantic-evals (`BaseEvaluator.as_spec`) serializes non-default fields only: none
    as null, several as a dict, and a single one that is the first dataclass field
    as a one-element list without its name. That name is not in the report, so the
    value is rendered positionally, `Judge('strict')`, rather than under a guessed key.

    A result whose name differs from the evaluator's name is a named output of a
    multi-output evaluator and gets its own id, `Name(...)[output]`.
    """
    arguments = source.arguments
    if not arguments:
        rendered: list[str] = []
    elif isinstance(arguments, dict):
        rendered = [f"{key}={_render(arguments[key])}" for key in sorted(arguments)]
    else:
        rendered = [_render(value) for value in arguments]
    base = f"{source.name}({', '.join(rendered)})"
    return base if output_name == source.name else f"{base}[{output_name}]"


def parse_pydantic_evals(text: str, *, default_name: str) -> EvalRun:
    try:
        document = loads_json(text)
    except json.JSONDecodeError as exc:
        raise LoadError(f"pydantic-evals report is not valid JSON ({exc.msg})") from exc
    return _from_document(document, default_name=default_name)


def from_pydantic_evals(
    report: EvaluationReport[Any, Any, Any], *, dataset: Dataset[Any, Any, Any] | None = None
) -> EvalRun:
    """Convert an in-memory EvaluationReport. Requires the `pydantic-evals` extra.

    With the Dataset that produced the report, attachment is recorded: see the module
    docstring. The dataset must match the report case for case, or LoadError is raised.
    """
    try:
        from pydantic_evals import Dataset
        from pydantic_evals.reporting import EvaluationReport
    except ImportError as exc:
        raise ImportError(
            "the in-memory pydantic-evals path needs the optional extra: "
            "pip install 'eval-preflight[pydantic-evals]'"
        ) from exc
    if not isinstance(report, EvaluationReport):
        raise TypeError(f"expected a pydantic_evals EvaluationReport, got {type(report).__name__}")
    if dataset is not None and not isinstance(dataset, Dataset):
        raise TypeError(f"expected a pydantic_evals Dataset, got {type(dataset).__name__}")

    attachment = None if dataset is None else _attachment(dataset)
    run = _from_document(_document(report), default_name=report.name, attachment=attachment)
    run = run.model_copy(
        update={
            "source_version": importlib.metadata.version("pydantic-evals"),
            "reported_aggregates": _reported_aggregates(report),
        }
    )
    run._attachment_known = attachment is not None
    return run


def _spec(source: EvaluatorSpec) -> dict[str, Any]:
    """An EvaluatorSpec as the JSON report writes it. Arguments go through
    to_jsonable_python, as pydantic-evals' own serializer does, so ids match the JSON path."""
    arguments = to_jsonable_python(source.arguments, serialize_unknown=True)
    return {"name": source.name, "arguments": arguments}


def _attachment(dataset: Dataset[Any, Any, Any]) -> dict[str, list[_Attached]]:
    """Report case name -> evaluators attached to that case.

    Mirrors pydantic-evals: a case is reported as `case.name or f"Case {i}"` (1-based,
    `Dataset._build_tasks_to_run`) and runs `case.evaluators + dataset.evaluators`; each
    result's source is `evaluator.as_spec()` and a failure is named
    `evaluator.get_default_evaluation_name()` (`run_evaluator`).
    """
    attachment: dict[str, list[_Attached]] = {}
    for i, case in enumerate(dataset.cases, 1):
        name = case.name or f"Case {i}"
        if name in attachment:
            raise LoadError(f"dataset: two cases are reported as {name!r}")
        attached = [
            _Attached(
                source=_Source.model_validate(_spec(evaluator.as_spec())),
                name=evaluator.get_default_evaluation_name(),
            )
            for evaluator in [*case.evaluators, *dataset.evaluators]
        ]
        ids = [_base_id(a.source) for a in attached]
        duplicates = sorted({x for x in ids if ids.count(x) > 1})
        if duplicates:
            # SPEC §15, amendment 4: two evaluators with one spec share an id, so which one
            # produced a result (and which stayed silent) cannot be told apart.
            raise LoadError(
                f"dataset: case {name!r} has two evaluators with the same id {duplicates[0]!r}"
            )
        attachment[name] = attached
    return attachment


def _document(report: EvaluationReport[Any, Any, Any]) -> dict[str, Any]:
    """The JSON report's shape, read from attributes so inputs and outputs are never
    serialized."""

    def results(section: dict[str, Any]) -> dict[str, Any]:
        return {
            key: {"name": r.name, "value": r.value, "source": _spec(r.source)}
            for key, r in section.items()
        }

    return {
        "name": report.name,
        "dataset_name": report.dataset_name,
        "cases": [
            {
                "name": case.name,
                "source_case_name": case.source_case_name,
                "scores": results(case.scores),
                "assertions": results(case.assertions),
                "labels": results(case.labels),
                "evaluator_failures": [
                    {
                        "name": f.name,
                        "error_message": f.error_message,
                        "error_type": f.error_type,
                        "source": _spec(f.source),
                    }
                    for f in case.evaluator_failures
                ],
            }
            for case in report.cases
        ],
        "failures": [
            {
                "name": f.name,
                "source_case_name": f.source_case_name,
                "error_message": f.error_message,
            }
            for f in report.failures
        ],
    }


def _reported_aggregates(report: EvaluationReport[Any, Any, Any]) -> dict[str, float]:
    """report.averages(): scores, metrics and the assertion pass rate, by display name.
    Labels are distributions, not numbers, and are left out."""
    averages = report.averages()
    if averages is None:
        return {}
    reported: dict[str, float] = {**averages.metrics, **averages.scores}
    if averages.assertions is not None:
        reported["assertions"] = averages.assertions
    return reported


def _from_document(
    document: object,
    *,
    default_name: str,
    attachment: dict[str, list[_Attached]] | None = None,
) -> EvalRun:
    if not looks_pydantic_evals(document):
        raise LoadError("not a pydantic-evals report: expected an object with cases and failures")
    try:
        report = _Report.model_validate(document)
    except ValidationError as exc:
        raise LoadError(f"invalid pydantic-evals report: {exc}") from exc

    known_kinds = _known_kinds(report.cases)
    if attachment is not None:
        _match(report, attachment)
    cases = [_case(c, known_kinds, attachment) for c in report.cases]
    cases += [
        CaseResult(
            case_id=case_id,
            run_index=run_index,
            task_error=failure.error_message,
        )
        for failure in report.failures
        for case_id, run_index in [_case_run(failure.name, failure.source_case_name)]
    ]
    if not cases:
        raise LoadError("no case results in input")
    try:
        return EvalRun(
            name=report.dataset_name or report.name or default_name,
            source=SOURCE,
            cases=cases,
        )
    except ValidationError as exc:
        raise LoadError(str(exc)) from exc


def _render(value: Any) -> str:
    """repr() of a JSON value, with dict keys sorted at every level."""
    if isinstance(value, dict):
        items = ", ".join(f"{key!r}: {_render(value[key])}" for key in sorted(value))
        return f"{{{items}}}"
    if isinstance(value, list):
        return f"[{', '.join(_render(item) for item in value)}]"
    return repr(value)


def _require_source(source: _Source | None, case_name: str, display_name: str) -> _Source:
    # SPEC §7.2 identity guard: without source metadata the attribution cannot be
    # verified, and guessing it from the display key is the bug we exist to catch.
    if source is None:
        raise LoadError(
            f"case {case_name!r}: evaluator {display_name!r} has no source metadata; "
            "its identity cannot be verified"
        )
    return source


def _known_kinds(cases: list[_Case]) -> dict[str, Kind]:
    kinds: dict[str, Kind] = {}
    for case in cases:
        for section, kind in _SECTIONS:
            for key, result in getattr(case, section).items():
                source = _require_source(result.source, case.name, key)
                kinds[evaluator_id(source, result.name)] = kind
    return kinds


def _match(report: _Report, attachment: dict[str, list[_Attached]]) -> None:
    """The report must come from this dataset: the same cases, and every result from an
    evaluator attached to its case. Otherwise the attachment would be wrong, not unknown."""
    runs = [(c.name, c.source_case_name) for c in report.cases]
    runs += [(f.name, f.source_case_name) for f in report.failures]
    reported = {_case_run(name, source_case_name)[0] for name, source_case_name in runs}
    if reported != set(attachment):
        missing = sorted(set(attachment) - reported)
        extra = sorted(reported - set(attachment))
        parts = [
            f"{label} {names}"
            for label, names in (("not in the report:", missing), ("not in the dataset:", extra))
            if names
        ]
        raise LoadError("the dataset does not match the report: cases " + "; ".join(parts))
    for case in report.cases:
        case_id, _ = _case_run(case.name, case.source_case_name)
        attached = {_base_id(a.source) for a in attachment[case_id]}
        unattached = sorted(_produced(case) - attached)
        if unattached:
            raise LoadError(
                f"the dataset does not match the report: case {case.name!r} has a result "
                f"from {unattached[0]}, which the dataset does not attach to {case_id!r}"
            )


def _base_id(source: _Source) -> str:
    """The evaluator's own id, without a named-output suffix."""
    return evaluator_id(source, source.name)


def _produced(case: _Case) -> set[str]:
    """Base ids of the evaluators with a result or a failure on this case-run."""
    sources = [
        _require_source(r.source, case.name, key)
        for section, _ in _SECTIONS
        for key, r in getattr(case, section).items()
    ]
    sources += [_require_source(f.source, case.name, f.name) for f in case.evaluator_failures]
    return {_base_id(source) for source in sources}


def _case(
    case: _Case, known_kinds: dict[str, Kind], attachment: dict[str, list[_Attached]] | None
) -> CaseResult:
    case_id, run_index = _case_run(case.name, case.source_case_name)
    measurements = []
    for section, kind in _SECTIONS:
        for key, result in getattr(case, section).items():
            source = _require_source(result.source, case.name, key)
            ref = EvaluatorRef(id=evaluator_id(source, result.name), display_name=key, kind=kind)
            measurements.append(Measurement(evaluator=ref, value=result.value))
    for failure in case.evaluator_failures:
        # A failure carries the evaluator's own name: a scalar evaluator's results use the
        # same name, so they share an id; a multi-output evaluator's outputs are unknown.
        source = _require_source(failure.source, case.name, failure.name)
        identity = evaluator_id(source, failure.name)
        ref = EvaluatorRef(
            id=identity,
            display_name=failure.name,
            # A failure does not say which section the evaluator writes to (SPEC §7.2).
            kind=known_kinds.get(identity, "score"),
        )
        measurements.append(Measurement(evaluator=ref, value=None, error=_error(failure)))
    if attachment is not None:
        measurements += _silent(case, attachment[case_id], known_kinds)
    return CaseResult(case_id=case_id, run_index=run_index, measurements=measurements)


def _silent(
    case: _Case, attached: list[_Attached], known_kinds: dict[str, Kind]
) -> list[Measurement]:
    """Explicit null measurements for attached evaluators that produced neither a result
    nor a failure on this case-run (in pydantic-evals: an empty dict of named outputs).

    The null is filed under the id the adapter gives that evaluator's failures, built
    from its own default evaluation name: which named outputs it would have returned is
    not recorded anywhere, so no output key is invented.
    """
    produced = _produced(case)
    measurements = []
    for evaluator in attached:
        if _base_id(evaluator.source) in produced:
            continue
        identity = evaluator_id(evaluator.source, evaluator.name)
        ref = EvaluatorRef(
            id=identity, display_name=evaluator.name, kind=known_kinds.get(identity, "score")
        )
        measurements.append(Measurement(evaluator=ref, value=None))
    return measurements


def _error(failure: _EvaluatorFailure) -> str:
    # pydantic-evals 2.x already prefixes error_message with the exception type
    # ("RuntimeError: judge quota exhausted"); add the type only when it is missing.
    message, error_type = failure.error_message, failure.error_type
    if error_type and not message.startswith(f"{error_type}:"):
        return f"{error_type}: {message}"
    return message


def _case_run(name: str, source_case_name: str | None) -> tuple[str, int]:
    """(case_id, run_index): repeats are named "<case> [i/n]" with a 1-based i."""
    if source_case_name is None:
        return name, 0
    match = _REPEAT_SUFFIX.search(name)
    if match is None or name[: match.start()] != source_case_name:
        raise LoadError(
            f"case {name!r}: has source_case_name {source_case_name!r} "
            "but no matching ' [i/n]' repeat suffix"
        )
    index, total = int(match.group(1)), int(match.group(2))
    if not 1 <= index <= total:
        raise LoadError(f"case {name!r}: repeat index {index} outside 1..{total}")
    return source_case_name, index - 1
