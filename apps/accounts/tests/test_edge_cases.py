"""The unusual paths through sign-up and sign-in."""

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from apps.accounts import services

pytestmark = pytest.mark.django_db
User = get_user_model()


@pytest.fixture(autouse=True)
def clear_counters():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def student():
    return User.objects.create_user(
        username="edge", email="edge@farmingdale.edu", password="pw-12345!"
    )


def test_register_sends_a_signed_in_student_home(client, student):
    client.force_login(student)
    assert client.get(reverse("register")).url == reverse("home")


def test_sign_in_sends_a_signed_in_student_to_their_profile(client, student):
    client.force_login(student)
    assert client.get(reverse("login")).url == reverse("profile")


def test_an_offsite_next_is_ignored_when_already_signed_in(client, student):
    client.force_login(student)
    response = client.get(reverse("login"), {"next": "https://example.com/"})
    assert response.url == reverse("profile")


@pytest.mark.parametrize(
    "uidb64",
    [
        "a",  # not valid base64
        urlsafe_base64_encode(b"\xff\xfe"),  # not text
        urlsafe_base64_encode(b"not-an-id"),
        urlsafe_base64_encode(b"0" * 24),  # a real-looking id with no account
    ],
)
def test_a_damaged_confirmation_link_is_refused_politely(client, uidb64):
    url = reverse("confirm_email", kwargs={"uidb64": uidb64, "token": "bad-token"})
    response = client.get(url, follow=True)
    assert response.status_code == 200
    assert b"invalid or expired" in response.content


def test_a_wrong_token_does_not_activate_the_account(client, student):
    User.objects.filter(pk=student.pk).update(is_active=False)
    uidb64 = urlsafe_base64_encode(force_bytes(student.pk))
    client.get(reverse("confirm_email", kwargs={"uidb64": uidb64, "token": "bad-token"}))
    student.refresh_from_db()
    assert not student.is_active


@pytest.fixture
def expiring_counter(monkeypatch):
    """The cache entry disappears between add() and incr()."""

    def gone(*args, **kwargs):
        raise ValueError("no such key")

    monkeypatch.setattr(services.cache, "incr", gone)


def test_a_sign_in_counter_that_expires_starts_again_at_one(expiring_counter):
    assert services.record_failed_sign_in("203.0.113.9") is False
    assert not services.is_sign_in_locked("203.0.113.9")


def test_a_reset_counter_that_expires_starts_again_at_one(expiring_counter):
    assert services.allow_password_reset_email("edge@farmingdale.edu") is True
