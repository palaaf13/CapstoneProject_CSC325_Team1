"""RH-32: reply alerts and reminders."""

from datetime import timedelta
from uuid import uuid4

import pytest
from bson import ObjectId
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from apps.community import services as community
from apps.community.models import Post
from apps.notifications import services
from apps.notifications.forms import DATETIME_INPUT_FORMAT
from apps.notifications.models import Notification, Reminder

pytestmark = pytest.mark.django_db
INBOX = reverse("notifications:inbox")
NEW = reverse("notifications:reminder_create")


def make_user(name=None):
    name = name or f"student-{uuid4().hex[:8]}"
    return get_user_model().objects.create_user(
        username=name, email=f"{name}@farmingdale.edu", password="pw-12345!"
    )


@pytest.fixture
def author():
    return make_user("author")


@pytest.fixture
def post(author):
    return Post.objects.create(author=author, title="Is CSC 325 worth it?", body="Asking.")


def local(dt):
    return timezone.localtime(dt).strftime(DATETIME_INPUT_FORMAT)


# -- reply alerts --------------------------------------------------------------
def test_a_reply_alerts_the_posts_author(post, author):
    replier = make_user("replier")
    comment = community.add_comment(replier, post, "Yes, take it.")
    note = Notification.objects.get()
    assert note.user == author and note.read_at is None
    assert note.text == "replier replied to “Is CSC 325 worth it?”"
    assert note.url == f"/feed/posts/{post.pk}/#comment-{comment.comment_id}"
    assert services.unread_count(author) == 1
    assert services.unread_count(replier) == 0


def test_replying_to_your_own_post_alerts_no_one(post, author):
    community.add_comment(author, post, "Bump.")
    assert not Notification.objects.exists()


def test_a_long_title_is_shortened(author):
    long_post = Post.objects.create(author=author, title="x" * 150)
    community.add_comment(make_user(), long_post, "Hi")
    assert len(Notification.objects.get().text) < 120


def test_a_failed_alert_never_stops_the_comment(post, monkeypatch):
    def broken(**kwargs):
        raise RuntimeError("database hiccup")

    monkeypatch.setattr(Notification.objects, "create", broken)
    community.add_comment(make_user(), post, "Still saved")
    post.refresh_from_db()
    assert post.comment_count == 1


def test_the_page_shows_new_replies_once_then_marks_them_read(client, post, author):
    community.add_comment(make_user("replier"), post, "Yes.")
    client.force_login(author)
    first = client.get(INBOX).content.decode()
    assert "replier replied to" in first and ">New<" in first
    assert services.unread_count(author) == 0
    assert ">New<" not in client.get(INBOX).content.decode()


def test_students_see_only_their_own(client, post):
    community.add_comment(make_user("replier"), post, "Yes.")
    client.force_login(make_user("someone-else"))
    assert "replier replied to" not in client.get(INBOX).content.decode()


def test_the_top_bar_shows_the_count(client, post, author):
    community.add_comment(make_user(), post, "One")
    community.add_comment(make_user(), post, "Two")
    client.force_login(author)
    body = client.get(reverse("community:feed")).content.decode()
    assert "Notifications, 2 new" in body


def test_signed_out_visitors_get_no_bell_and_no_page(client):
    assert 'href="/notifications/"' not in client.get(reverse("community:feed")).content.decode()
    response = client.get(INBOX)
    assert response.status_code == 302 and "/login/" in response.url


# -- reminders ---------------------------------------------------------------
def test_setting_a_reminder(client, author):
    client.force_login(author)
    due = timezone.now() + timedelta(days=2)
    response = client.post(NEW, {"text": "  Register   for spring ", "due_at": local(due)})
    assert response.url == INBOX
    reminder = Reminder.objects.get()
    assert reminder.user == author and reminder.text == "Register for spring"
    page = client.get(INBOX).content.decode()
    assert "Register for spring" in page and "Due now" not in page
    assert services.unread_count(author) == 0


@pytest.mark.parametrize(
    ("text", "offset", "field"),
    [
        ("Study", timedelta(minutes=-5), "due_at"),
        ("Study", timedelta(days=400), "due_at"),
        ("   ", timedelta(days=1), "text"),
        ("x" * 141, timedelta(days=1), "text"),
    ],
)
def test_bad_reminders_are_refused(client, author, text, offset, field):
    client.force_login(author)
    response = client.post(NEW, {"text": text, "due_at": local(timezone.now() + offset)})
    assert response.status_code == 400
    assert field in response.context["form"].errors
    assert not Reminder.objects.exists()


def test_a_reminder_that_is_due_shows_and_counts(client, author):
    Reminder.objects.create(user=author, text="Pay the parking ticket", due_at=timezone.now())
    assert services.unread_count(author) == 1
    client.force_login(author)
    page = client.get(INBOX).content.decode()
    assert "Due now" in page and "Pay the parking ticket" in page
    # Opening the page does not clear a reminder; only Done does.
    assert services.unread_count(author) == 1


def test_done_clears_a_reminder(client, author):
    reminder = Reminder.objects.create(user=author, text="Call advisor", due_at=timezone.now())
    client.force_login(author)
    response = client.post(reverse("notifications:reminder_done", args=[reminder.pk]))
    assert response.url == INBOX
    reminder.refresh_from_db()
    assert reminder.done_at is not None
    assert "Call advisor" not in client.get(INBOX).content.decode()


@pytest.mark.parametrize("reminder_id", ["nope", str(ObjectId())])
def test_done_on_an_unknown_reminder_is_404(client, author, reminder_id):
    client.force_login(author)
    url = reverse("notifications:reminder_done", args=[reminder_id])
    assert client.post(url).status_code == 404


def test_no_one_can_finish_someone_elses_reminder(client, author):
    reminder = Reminder.objects.create(user=author, text="Mine", due_at=timezone.now())
    client.force_login(make_user())
    assert (
        client.post(reverse("notifications:reminder_done", args=[reminder.pk])).status_code == 404
    )
    reminder.refresh_from_db()
    assert reminder.done_at is None


def test_reminders_are_capped(client, author):
    later = timezone.now() + timedelta(days=1)
    Reminder.objects.bulk_create(
        Reminder(user=author, text=f"r{i}", due_at=later)
        for i in range(services.MAX_OPEN_REMINDERS)
    )
    client.force_login(author)
    response = client.post(NEW, {"text": "One more", "due_at": local(later)})
    assert response.status_code == 400
    assert Reminder.objects.count() == services.MAX_OPEN_REMINDERS


def test_writes_need_post(client, author):
    client.force_login(author)
    assert client.get(NEW).status_code == 405
