"""Malformed authoring and false deductions cannot be hidden in unused routes."""

import pytest

from test_mysterystore_scenarios import BELLS, C, GRUB, LOOKOUT, SUSPECTS, case_document, pair

from grimoire.core.identity import ChatRef, KnowledgeRef
from grimoire.mysteries import MysteryRefused, parse_case


CHAT = ChatRef(C, "harbor")
ANSWER = (GRUB, BELLS[1])


def pin(event_id):
    return {"event": str(KnowledgeRef(C, "event", event_id)), "etag": "sha256:" + "0" * 64}


@pytest.mark.parametrize("possible,reason", [([], "invalid_case"), ([pair(LOOKOUT, BELLS[0])], "unfair_case"),
                                            ([pair(suspect, bell) for suspect in SUSPECTS for bell in BELLS],
                                             "invalid_case")])
def test_optional_clue_is_subject_to_the_same_truth_and_constraint_checks(possible, reason):
    data = case_document(pin)
    data["clues"][-1]["possible"] = possible
    with pytest.raises(MysteryRefused) as refused:
        parse_case(data, CHAT).validate_answer(ANSWER)
    assert refused.value.reason == reason


def test_incident_has_no_discoverable_trace_alias():
    data = case_document(pin)
    data["clues"][-1]["source"] = data["incident"]
    with pytest.raises(MysteryRefused, match="bounded authoring"):
        parse_case(data, CHAT)


@pytest.mark.parametrize("problem", ["same-source", "same-selector", "unfair-pair", "duplicate-method", "bool-moment",
                                     "cross-campaign", "hidden-field"])
def test_bad_independence_and_unbounded_authoring_fail_closed(problem):
    data = case_document(pin)
    if problem == "same-source":
        data["clues"][2]["source"] = data["clues"][0]["source"]
    elif problem == "same-selector":
        data["approaches"][1]["selectors"][0] = data["approaches"][0]["selectors"][0]
    elif problem == "unfair-pair":
        data["clues"][1]["possible"] = data["clues"][0]["possible"]
    elif problem == "duplicate-method":
        data["clues"][-1]["selector"] = data["clues"][0]["selector"]
    elif problem == "bool-moment":
        data["windows"][0]["sequence"] = True
    elif problem == "cross-campaign":
        data["incident"]["event"] = "campaign:elsewhere#event/other"
    else:
        data["clues"][0]["raw_event"] = "never a clue field"
    with pytest.raises(MysteryRefused):
        parse_case(data, CHAT).validate_answer(ANSWER)
