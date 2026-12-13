# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Variant-scoped grounding of quantities, age ranges and typed identifiers."""

import re
from collections.abc import Iterator
from decimal import Decimal

from django.conf import settings
from django.utils.module_loading import import_string

from django_enrichment.models import ContentProposal
from django_enrichment.services import proposal_scope, qa_numbers

NO_EVIDENCE = "NO_EVIDENCE"
_NUMBER = r"(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[.,]\d+)?"
_SEPARATOR = r"\s*(?:[-–—]|\bto\b)\s*"
_QUANTITY = re.compile(
    rf"(?<![\w.,])(?:(?P<start>{_NUMBER}){_SEPARATOR})?(?P<number>{_NUMBER})\s*"
    rf"(?P<unit>{qa_numbers.QUANTITY_UNITS})(?!\w|/(?!\s*\d))",
    re.IGNORECASE,
)
_AGE_RANGE = re.compile(rf"(?<![\w.,])(?P<start>\d+){_SEPARATOR}(?P<end>\d+)\s*(?:years?|yrs?)\b", re.IGNORECASE)
_CELL_MODEL = re.compile(r"INR(18650|21700)-([A-Z0-9]+)", re.IGNORECASE)
_MARKUP = re.compile(r"<[^>]*>|&#?\w+;")


def enabled(proposal: ContentProposal) -> bool:
    module = proposal.target_module
    sources = getattr(settings, "ENRICHMENT_GROUNDING_SOURCES", {})
    channels = getattr(settings, "ENRICHMENT_GROUNDING_CHANNELS", {})
    return module in sources and (module not in channels or proposal_scope.channel_of(proposal) in channels[module])


def _records(proposal: ContentProposal, field: str) -> Iterator[dict]:
    provider = import_string(settings.ENRICHMENT_GROUNDING_SOURCES[proposal.target_module])
    channel = proposal_scope.channel_of(proposal)
    for record in provider(proposal):
        if (
            record.get("subject_ref") == proposal.subject_ref
            and record.get("channel") == channel
            and str(record.get("source_ref") or "").strip()
            and isinstance(record.get("excerpt"), str)
            and record["excerpt"].strip()
            and (not field or record.get("field") == field)
        ):
            yield record


def _number(text: str) -> Decimal:
    return Decimal("".join(text.split()).replace(",", "."))


def _unit(text: str) -> str:
    unit = text.casefold()
    return "km/h" if unit == "kph" else unit


def _claims(text: str) -> Iterator[tuple[str, tuple, str]]:
    text = _MARKUP.sub(" ", text)
    for match in _QUANTITY.finditer(text):
        number, unit = _number(match["number"]), _unit(match["unit"])
        if match["start"] is not None:
            yield "quantity range", (_number(match["start"]), number, unit), match.group()
        else:
            yield "quantity", (number, unit), match.group()
    for match in _AGE_RANGE.finditer(text):
        yield "age range", (int(match["start"]), int(match["end"])), match.group()
    for token in qa_numbers.identifiers(text):
        yield "identifier", (token.text.upper(),), token.text


def _source_claims(excerpt: str) -> Iterator[tuple[str, tuple]]:
    for kind, value, _ in _claims(excerpt):
        yield kind, value
        if kind == "identifier" and (match := _CELL_MODEL.fullmatch(value[0])):
            yield kind, (match[1],)
            yield kind, (match[2],)


def _warning(kind: str, display: str) -> dict:
    return {
        "code": NO_EVIDENCE,
        "message": f"No matching source excerpt for this variant's {kind}: {display}. Review manually.",
    }


def _dimension(kind: str, value: tuple) -> str | None:
    if kind in ("quantity", "quantity range"):
        return value[-1]
    return kind if kind == "age range" else None


def _conflicting(field: str, kind: str, value: tuple, available: set[tuple[str, tuple]]) -> bool:
    dimension = _dimension(kind, value)
    if not field or dimension is None:
        return False
    return any(
        _dimension(other_kind, other_value) == dimension and (other_kind, other_value) != (kind, value)
        for other_kind, other_value in available
    )


def _feature_set_warnings(proposal: ContentProposal, value: dict) -> list[dict]:
    key = value.get("featureset_idx")
    grounded = {record["featureset_idx"] for record in _records(proposal, "") if record.get("featureset_idx")}
    if key and grounded == {key}:
        return []
    return [_warning("feature set", str(key or "(missing)"))]


def _value_text(value: dict, field: str) -> str:
    if isinstance(value.get("text"), str):
        return value["text"]
    unit = value.get("unit") or getattr(settings, "ENRICHMENT_GROUNDING_UNITS", {}).get(field)
    if unit and value.get("value") is not None:
        return f"{value['value']} {unit}"
    return ""


def validate(
    proposal: ContentProposal, value: dict, text_fields: Iterator[tuple[str, str]]
) -> tuple[list[dict], set[str]]:
    """Return no-evidence warnings and the claims already covered for the legacy scanner."""
    if not enabled(proposal):
        return [], set()
    if proposal.target_kind == "feature_set":
        return _feature_set_warnings(proposal, value), set()
    field = str((proposal.target_locator or {}).get("feature_idx") or "")
    text = _value_text(value, field)
    claims = list(_claims(text)) + [claim for _, child in text_fields for claim in _claims(child)]
    expected_unit = getattr(settings, "ENRICHMENT_GROUNDING_UNITS", {}).get(field)
    if expected_unit in ("year", "years") and not any(kind == "age range" for kind, _, _ in claims):
        return [_warning("age range", text or "(missing)")], set()
    if not claims:
        if expected_unit:
            return [_warning("typed value", text or "(missing)")], set()
        return [], set()
    records = list(_records(proposal, field))
    available = {claim for record in records for claim in _source_claims(record["excerpt"])}
    numbers = {number for _, _, label in claims for number in qa_numbers.values_in(label)}
    warnings = [
        _warning(kind, label)
        for kind, claim, label in claims
        if (kind, claim) not in available or _conflicting(field, kind, claim, available)
    ]
    return warnings, numbers
