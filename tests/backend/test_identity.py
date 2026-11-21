"""Caller identity from validated token claims."""

import pytest

from envplat_backend.identity import Role, caller_from_claims


@pytest.mark.parametrize(
    "groups", [["requester", "approver"], "[requester approver]"], ids=["list", "bracketed"]
)
def test_groups_are_read_in_either_claim_form(groups: object) -> None:
    caller = caller_from_claims({"sub": "s-1", "username": "alice", "cognito:groups": groups})
    assert caller.roles == {Role.REQUESTER, Role.APPROVER}


def test_unknown_groups_and_missing_claim_grant_nothing() -> None:
    assert caller_from_claims({"sub": "s-1", "cognito:groups": "[admin]"}).roles == set()
    assert caller_from_claims({"sub": "s-1"}).roles == set()


def test_identity_is_the_subject_not_the_username() -> None:
    caller = caller_from_claims({"sub": "s-1", "username": "alice"})
    assert (caller.subject, caller.username) == ("s-1", "alice")
