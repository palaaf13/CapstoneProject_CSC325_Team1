"""Every file a page asks for with {% static %} must be in the repo."""

import re
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
BUILT = {"css/site.css"}  # made by the Tailwind build, so not in git
# The Parking page's images were never added to git. Delete this once they are.
PARKING_IMAGES = {
    "parking/logo-ram.png",
    "parking/rambo-speaking.gif",
    "parking/rambo-still.webp",
    "parking/student-driving.gif",
    "parking/student-still.webp",
}
USED = sorted(
    {
        name
        for folder in ("templates", "apps")
        for page in (ROOT / folder).rglob("*.html")
        for name in re.findall(r"{% static ['\"]([^'\"]+)", page.read_text(encoding="utf-8"))
    }
    - BUILT
)


def test_the_search_finds_static_files():
    assert len(USED) > 10


@pytest.mark.parametrize(
    "name",
    [
        pytest.param(n, marks=pytest.mark.xfail(reason="image missing from git"))
        if n in PARKING_IMAGES
        else n
        for n in USED
    ],
)
def test_static_file_exists(name):
    assert (ROOT / "static" / name).is_file()
