# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

import pytest

from django_enrichment.models import ContentProposal
from django_enrichment.services import proposal_service, qa_service


@pytest.mark.parametrize(
    ("text", "identifier"),
    [
        ("Samsung 50S", "50S"),
        ("21700", "21700"),
        ("Samsung 50E 21700", "21700"),
        ("INR21700-40T", "INR21700-40T"),
        ("INR21700-50E", "INR21700-50E"),
        ("18650", "18650"),
        ("XT60", "XT60"),
    ],
)
def test_typed_identifiers_are_not_numeric_claims(text, identifier):
    from django_enrichment.services import qa_numbers

    assert identifier in {token.text for token in qa_numbers.identifiers(text)}
    assert list(qa_service.number_warnings(text, set())) == []


@pytest.mark.parametrize("text", ["21700 W", "18650 km", "48V", "50s", "20Ah"])
def test_number_still_checked_when_it_is_a_quantity(text):
    assert list(qa_service.number_warnings(text, set()))


def source_for(proposal):
    snippets = {
        "EXACT": ("EXACT", "default", "48 V, 20 Ah"),
        "SIBLING": ("OTHER", "default", "48 V, 20 Ah"),
        "WRONG_UNIT": ("WRONG_UNIT", "default", "48 W, 20 Ah"),
        "CAPACITY_ONLY": ("CAPACITY_ONLY", "default", "20 Ah"),
        "CONFLICT": ("CONFLICT", "default", "48 V / 60 V, 20 Ah"),
        "WRONG_CHANNEL": ("WRONG_CHANNEL", "other", "48 V, 20 Ah"),
        "AGE": ("AGE", "default", "Recommended for 8–10 years"),
        "AGE_WRONG": ("AGE_WRONG", "default", "8 W and 10 Ah"),
        "IDENTIFIER": ("IDENTIFIER", "default", "Samsung 50S"),
        "FEATURE_SET": ("FEATURE_SET", "default", "Manufacturer class: city bike"),
    }
    if proposal.subject_ref in snippets:
        sku, channel, excerpt = snippets[proposal.subject_ref]
        return [
            {
                "subject_ref": sku,
                "channel": channel,
                "source_ref": "catalogue/spec",
                "excerpt": excerpt,
                "field": proposal.target_locator.get("feature_idx"),
                "featureset_idx": "city_bike",
            }
        ]
    return []


@pytest.fixture
def grounding_provider(settings):
    settings.ENRICHMENT_GROUNDING_SOURCES = {"pim": f"{__name__}.source_for"}
    settings.ENRICHMENT_GROUNDING_UNITS = {"battery_voltage": "V", "age_range": "years"}


def intake(sku, value, *, feature_idx="battery_config", kind="attribute_value"):
    return proposal_service.intake(
        target_module="pim",
        subject_ref=sku,
        target_kind=kind,
        target_locator={"channel": "default", "feature_idx": feature_idx},
        proposed_value=value,
    )


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
@pytest.mark.parametrize(
    ("sku", "value", "should_warn"),
    [
        ("EXACT", "48V 20Ah", False),
        ("EXACT", "48V/20Ah lithium battery", False),
        ("CAPACITY_ONLY", "48V/20Ah lithium battery", True),
        ("CONFLICT", "48V/20Ah lithium battery", True),
        ("SIBLING", "48V 20Ah", True),
        ("WRONG_UNIT", "48V 20Ah", True),
        ("WRONG_CHANNEL", "48V 20Ah", True),
        ("AGE", "8-10 years old", False),
        ("AGE_WRONG", "8-10 years old", True),
        ("IDENTIFIER", "Samsung 50S", False),
        ("UNKNOWN", "Samsung 50S", True),
    ],
)
def test_evidence_is_tied_to_variant_unit_and_range(sku, value, should_warn):
    proposal = intake(sku, {"text": value})
    assert bool(proposal.warnings) is should_warn
    assert {warning["code"] for warning in proposal.warnings} <= {"NO_EVIDENCE"}


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_typed_quantity_still_needs_source():
    assert not intake("EXACT", {"value": "48"}, feature_idx="battery_voltage").warnings
    assert intake("WRONG_UNIT", {"value": "48"}, feature_idx="battery_voltage").warnings


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
@pytest.mark.parametrize("text", ["", "kids only", "in the range of 8 to 10", "20 Ah"])
def test_unparsed_age_range_never_passes_for_matching_unrelated_text(text):
    proposal = intake("AGE", {"text": text}, feature_idx="age_range")
    assert proposal.warnings[0]["code"] == "NO_EVIDENCE"


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_module_other_channels_keep_their_existing_checks(settings):
    settings.ENRICHMENT_GROUNDING_CHANNELS = {"pim": ["store"]}
    proposal = intake("UNKNOWN", {"featureset_idx": "city_bike"}, kind="feature_set")
    assert proposal.warnings == []
    assert qa_service.recheck(proposal).standard_checked_at is None


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_adapter", "grounding_provider")
def test_feature_set_recheck_makes_outcome_explicit_and_bulk_excludes_missing_evidence(admin_user):
    supported = intake("FEATURE_SET", {"featureset_idx": "city_bike"}, kind="feature_set")
    unsupported = intake("UNKNOWN", {"featureset_idx": "city_bike"}, kind="feature_set")

    qa_service.recheck(supported)
    qa_service.recheck(unsupported)
    assert supported.standard_checked_at is not None
    assert unsupported.warnings[0]["code"] == "NO_EVIDENCE"

    result = proposal_service.bulk_accept({"module": "pim"}, user=admin_user)
    assert result["applied"] == [supported.pk]
    # Legacy rows can have no saved warnings. Explicit-ID bulk callers must still revalidate.
    ContentProposal.objects.filter(pk=unsupported.pk).update(warnings=[])
    assert proposal_service.apply_many([unsupported.pk], user_id=admin_user.pk)["failed"] == [unsupported.pk]
    unsupported.refresh_from_db()
    assert unsupported.status == "pending"
