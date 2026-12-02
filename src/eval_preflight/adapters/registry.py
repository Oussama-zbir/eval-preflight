"""Pick an adapter for an input file and load it into an EvalRun."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eval_preflight.adapters import LoadError, loads_json
from eval_preflight.adapters.generic import looks_generic, parse_generic
from eval_preflight.adapters.promptfoo import looks_promptfoo, parse_promptfoo
from eval_preflight.adapters.pydantic_evals import (
    from_pydantic_evals,
    looks_pydantic_evals,
    parse_pydantic_evals,
)
from eval_preflight.model import EvalRun

if TYPE_CHECKING:
    from pydantic_evals import Dataset
    from pydantic_evals.reporting import EvaluationReport

PARSERS = {
    "generic": parse_generic,
    "pydantic-evals": parse_pydantic_evals,
    "promptfoo": parse_promptfoo,
}
FORMATS = ("auto", *PARSERS)


def _first_json_value(text: str) -> object:
    """The whole text as JSON, else its first non-blank line (JSONL)."""
    try:
        return loads_json(text)
    except json.JSONDecodeError:
        pass
    first = next(line for line in text.splitlines() if line.strip())
    try:
        return loads_json(first)
    except json.JSONDecodeError as exc:
        raise LoadError(f"input is not valid JSON or JSONL ({exc.msg})") from exc


def detect(text: str) -> str:
    document = _first_json_value(text)
    if looks_generic(document):
        return "generic"
    if looks_pydantic_evals(document):
        return "pydantic-evals"
    if looks_promptfoo(document):
        return "promptfoo"
    raise LoadError("could not detect the input format; pass --format explicitly")


def load(
    path: str | os.PathLike[str] | EvaluationReport[Any, Any, Any],
    format: str = "auto",
    *,
    dataset: Dataset[Any, Any, Any] | None = None,
) -> EvalRun:
    """Load an eval results file. format is one of FORMATS; "auto" detects it.

    An in-memory pydantic-evals EvaluationReport is converted by from_pydantic_evals,
    optionally with the Dataset that produced it (SPEC §15, amendment 6). Files are
    loaded as before: a file records no attachment, so dataset= is refused for them.
    """
    if format not in FORMATS:
        raise LoadError(f"unknown format {format!r}; expected one of {', '.join(FORMATS)}")
    if not isinstance(path, str | os.PathLike):
        if format not in ("auto", "pydantic-evals"):
            raise LoadError(f"an in-memory report is a pydantic-evals report, not {format!r}")
        return from_pydantic_evals(path, dataset=dataset)
    if dataset is not None:
        raise TypeError("dataset= needs an in-memory EvaluationReport, not a file path")
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LoadError(f"cannot read {path}: {exc}") from exc
    if not text.strip():
        raise LoadError("no case results in input")
    if format == "auto":
        format = detect(text)
    return PARSERS[format](text, default_name=path.stem)
