"""Small links must stay big enough to tap on a phone (24px, WCAG 2.5.8)."""

import re
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
# Templates whose small text links and tags are easy to miss on a phone.
TEMPLATES = [
    "campus/club_detail.html",
    "campus/partials/event_item.html",
    "community/partials/post_row.html",
    "community/post_detail.html",
    "partials/footer.html",
    "saved/partials/save_button.html",
]
SMALL = re.compile(
    r'<(?:a|button)\b[^>]*class="([^"]*(?:badge-neutral hover|rounded-sm text-meta)[^"]*)"', re.S
)


def test_tap_class_is_at_least_24px():
    css = (ROOT / "static/src/input.css").read_text(encoding="utf-8")
    assert re.search(r"\.tap \{[^}]*min-height: 1\.5rem", css)


@pytest.mark.parametrize("name", TEMPLATES)
def test_small_links_use_the_tap_class(name):
    html = (ROOT / "templates" / name).read_text(encoding="utf-8")
    missing = [classes for classes in SMALL.findall(html) if "tap" not in classes.split()]
    assert missing == []
    assert 'class="tap ' in html


BACK_LINKS = [
    "campus/club_detail.html",
    "campus/event_form.html",
    "catalog/course_detail.html",
    "catalog/professor_detail.html",
    "community/post_detail.html",
    "community/post_form.html",
    "moderation/report_form.html",
    "ratings/rate_form.html",
]


@pytest.mark.parametrize("name", BACK_LINKS)
def test_back_links_use_the_tap_class(name):
    html = (ROOT / "templates" / name).read_text(encoding="utf-8")
    assert re.search(r'class="tap [^"]*">\s*&larr;', html)


def luminance(color):
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    red, green, blue = [
        c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    ]
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def test_white_text_is_readable_on_both_ends_of_the_sign_in_button():
    css = (ROOT / "static/css/auth.css").read_text(encoding="utf-8")
    rule = re.search(r"\.rh-sign-in \{(.*?)\}", css, re.S).group(1)
    colors = re.findall(r"#[0-9a-f]{6}\b", re.search(r"linear-gradient\((.*)\)", rule).group(1))
    assert len(colors) == 2
    for color in colors:
        assert 1.05 / (luminance(color) + 0.05) >= 4.5


def test_the_ticker_returns_to_the_start_for_keyboard_users():
    css = (ROOT / "static/src/input.css").read_text(encoding="utf-8")
    assert re.search(r"\.ticker:has\(:focus-visible\) \.ticker-track \{\s*animation: none", css)


@pytest.mark.parametrize("name", ["campus/club_detail.html", "catalog/professor_detail.html"])
def test_contact_links_use_the_tap_class(name):
    html = (ROOT / "templates" / name).read_text(encoding="utf-8")
    links = re.findall(r'class="([^"]*text-accent-700 hover:underline)"', html)
    assert len(links) >= 3
    assert [classes for classes in links if "tap" not in classes.split()] == []
