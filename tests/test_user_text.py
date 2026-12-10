from types import SimpleNamespace

from a2a.types import Message, Part, Role

from sre_agent.server import platform_notes, user_text


def context(*texts: str):
    return SimpleNamespace(message=Message(role=Role.ROLE_USER, message_id="m", parts=[Part(text=t) for t in texts]))


def test_user_text_is_the_first_text_part_only():
    ctx = context("Who is on call for checkout-api?", "Current date and time: 2026-12-09T10:00Z", "Org policy: be nice")

    assert user_text(ctx) == "Who is on call for checkout-api?"


def test_later_parts_are_kept_as_context_not_question():
    ctx = context("q", "Current date and time: 2026-12-09T10:00Z", "Org policy: be nice")

    assert platform_notes(ctx) == "Current date and time: 2026-12-09T10:00Z\n\nOrg policy: be nice"


def test_no_text_gives_empty_question():
    assert user_text(SimpleNamespace(message=None)) == ""
    assert platform_notes(context("only the question")) == ""
