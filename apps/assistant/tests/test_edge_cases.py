"""Rambo when something goes wrong. The AI is always mocked."""

import pytest

from apps.assistant import rambo, services
from apps.assistant.models import RamboQuestion
from apps.assistant.rambo import Tool, ask, clean_links, is_allowed_url

from .fakes import FakeClient, answer, calls_tool

pytestmark = pytest.mark.django_db


@pytest.fixture
def ai(monkeypatch):
    fake = FakeClient(answer("Hello."))
    monkeypatch.setattr(services, "get_client", lambda: fake)
    return fake


def broken(*args, **kwargs):
    raise RuntimeError("database down")


def test_a_blank_question_costs_nothing(ai, make_student):
    assert services.ask(make_student(), "   ", []).fallback_reason == "empty_question"
    assert ai.calls == [] and not RamboQuestion.objects.exists()


def test_a_blank_question_is_also_refused_by_the_core_loop():
    client = FakeClient()
    assert ask("  ", client=client).fallback_reason == "empty_question"
    assert client.calls == []


def test_if_the_limit_cannot_be_checked_the_ai_is_not_called(ai, make_student, monkeypatch):
    monkeypatch.setattr(services, "_reserve_slot", broken)
    assert services.ask(make_student(), "Hi?", []).fallback_reason == "unavailable"
    assert ai.calls == []


def test_the_answer_still_shows_if_its_cost_cannot_be_saved(ai, make_student, monkeypatch):
    real_create = RamboQuestion.objects.create

    def create(**kwargs):
        slot = real_create(**kwargs)
        slot.save = broken
        return slot

    monkeypatch.setattr(RamboQuestion.objects, "create", create)
    assert services.ask(make_student(), "Hi?", []).ok


@pytest.mark.parametrize(("enabled", "key"), [(False, "test-key-not-real"), (True, "")])
def test_no_client_when_rambo_is_off_or_has_no_key(settings, enabled, key):
    settings.RAMBO_ENABLED, settings.ANTHROPIC_API_KEY = enabled, key
    assert services.get_client() is None


def test_an_unexpected_error_becomes_a_fallback():
    result = ask("Hi?", client=FakeClient(RuntimeError("secret detail")))
    assert result.fallback_reason == "unexpected_error:RuntimeError"


def test_a_tool_that_does_not_exist_is_reported_to_the_model():
    client = FakeClient(calls_tool("made_up", {}), answer("Sorry."))
    assert ask("Hi?", client=client).ok
    tool_result = client.calls[1]["messages"][-1]["content"][0]
    assert tool_result["is_error"] is True and "made_up" in tool_result["content"]


def test_a_huge_tool_result_is_cut_short():
    big = Tool("big", "", {}, lambda _: "x" * (rambo.MAX_TOOL_RESULT_CHARS * 2))
    client = FakeClient(calls_tool("big", {}), answer("Done."))
    ask("Hi?", tools=[big], client=client)
    content = client.calls[1]["messages"][-1]["content"][0]["content"]
    assert content.endswith("(truncated)")
    assert len(content) < rambo.MAX_TOOL_RESULT_CHARS + 50


@pytest.mark.parametrize("url", [None, 5, "", "https://farmingdale.edu:abc/", "http://[bad/"])
def test_damaged_urls_are_never_allowed(url):
    assert is_allowed_url(url) is False


def test_bare_links_are_kept_only_for_farmingdale():
    text, removed = clean_links("Go to https://www.farmingdale.edu/ or https://example.com/")
    assert "https://www.farmingdale.edu/" in text and "example.com" not in text
    assert removed == 1


def test_a_blank_question_without_javascript_redraws_the_page(client, make_student):
    client.force_login(make_student())
    response = client.post("/rambo/ask/", {"question": ""})
    assert response.status_code == 200
    assert response.context["form"].errors
    assert b"data-rambo-3d" in response.content


def test_signed_out_questions_without_javascript_go_to_sign_in(client):
    response = client.post("/rambo/ask/", {"question": "Hi?"})
    assert response.status_code == 302 and "/login/" in response.url


def test_fallback_links_find_clubs(make_club):
    club = make_club(name="Robotics Society")
    links = services.fallback_links("Is there a robotics group?")
    assert any(link.label == club.name for link in links)
