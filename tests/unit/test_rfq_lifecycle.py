"""The RFQ transition table: explicit, small, and impossible to bypass from a client."""

import itertools

import pytest

from procurement.models.enums import InquiryStatus as S
from procurement.services.rfq.lifecycle import (
    ACCEPTS_QUOTATIONS,
    MANUAL_ACTIONS,
    TERMINAL,
    TRANSITIONS,
    Actor,
    allowed,
    manual_actions,
)

SYSTEM_ONLY = {S.EVALUATION, S.APPROVAL_PENDING, S.APPROVED, S.REJECTED}


def test_every_status_has_a_row_and_terminal_states_have_no_exit() -> None:
    assert set(TRANSITIONS) == set(S)
    assert all(TRANSITIONS[t] == {} for t in TERMINAL)


def test_system_states_can_never_be_entered_manually() -> None:
    for source, targets in TRANSITIONS.items():
        for target, actor in targets.items():
            if target in SYSTEM_ONLY:
                assert actor is Actor.SYSTEM, (source, target)
                assert not allowed(source, target, Actor.MANUAL)


def test_manual_actions_map_to_manual_transitions_only() -> None:
    assert set(MANUAL_ACTIONS) == {"submit", "cancel", "close"}
    assert manual_actions(S.DRAFT) == ["submit", "cancel"]
    assert manual_actions(S.OPEN) == ["cancel", "close"]
    assert manual_actions(S.EVALUATION) == ["cancel", "close"]
    assert manual_actions(S.APPROVAL_PENDING) == []  # decided or superseded, never cancelled
    assert manual_actions(S.APPROVED) == ["close"]
    assert manual_actions(S.REJECTED) == ["close"]
    assert manual_actions(S.CLOSED) == manual_actions(S.CANCELLED) == []


def test_the_documented_happy_path_is_connected() -> None:
    path = [S.DRAFT, S.OPEN, S.EVALUATION, S.APPROVAL_PENDING, S.APPROVED, S.CLOSED]
    for here, there in itertools.pairwise(path):
        assert there in TRANSITIONS[here]


@pytest.mark.parametrize("target", [S.APPROVED, S.REJECTED])
def test_a_decision_is_only_reachable_from_approval_pending(target: S) -> None:
    sources = {s for s, t in TRANSITIONS.items() if target in t}
    assert sources == {S.APPROVAL_PENDING}


def test_quotations_are_only_accepted_while_collecting_or_evaluating() -> None:
    assert set(ACCEPTS_QUOTATIONS) == {S.OPEN, S.IMPORTED, S.EVALUATION}
    assert S.DRAFT not in ACCEPTS_QUOTATIONS and S.APPROVAL_PENDING not in ACCEPTS_QUOTATIONS
