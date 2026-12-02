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
