"""Rambo's answers come from a model, so nothing unsafe may reach the page."""

import pytest

from apps.assistant.templatetags.rambo_tags import rambo_markdown


def test_plain_html_is_escaped():
    html = rambo_markdown("<script>alert(1)</script>")
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_farmingdale_links_open_in_a_new_tab():
    html = rambo_markdown("[FSC](https://www.farmingdale.edu/registrar/)")
    assert 'href="https://www.farmingdale.edu/registrar/"' in html
    assert 'rel="noopener noreferrer"' in html


@pytest.mark.parametrize(
    "target",
    [
        "javascript:alert(1)",
        "https://example.com/",
        "https://farmingdale.edu.example.com/",
        "//example.com/",
        "/parking/",  # RamHub links are added by the page, never by the model
    ],
)
def test_other_links_become_plain_text(target):
    html = rambo_markdown(f"[click me]({target})")
    assert "<a " not in html and "click me" in html


def test_bold_bullets_and_paragraphs():
    html = rambo_markdown("**Hours**\n- Monday\n- Tuesday\nBye")
    assert "<p><strong>Hours</strong></p>" in html
    assert "<li>Monday</li><li>Tuesday</li></ul><p>Bye</p>" in html


def test_empty_answer():
    assert rambo_markdown("") == "" and rambo_markdown(None) == ""
