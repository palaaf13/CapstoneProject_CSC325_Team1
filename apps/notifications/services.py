"""Making, counting and clearing a student's notifications and reminders."""

import logging
from dataclasses import dataclass

from bson import ObjectId
from django.utils import timezone

from .models import Notification, Reminder

logger = logging.getLogger(__name__)

# Enough for a semester of reminders; stops a script from filling the collection.
MAX_OPEN_REMINDERS = 50
INBOX_LENGTH = 50


def notify_reply(*, post, comment, replier_name: str) -> Notification | None:
    """Tell a post's author someone commented. Nothing if they replied to themselves.

    A failure here is logged, never raised: the comment is already saved, and a
    missing alert is better than an error page.
    """
    if post.author_id == comment.author_id:
        return None
    title = post.title if len(post.title) <= 80 else post.title[:79] + "…"
    try:
        return Notification.objects.create(
            user_id=post.author_id,
            kind=Notification.Kind.REPLY,
            text=f"{replier_name} replied to “{title}”",
            url=f"/feed/posts/{post.pk}/#comment-{comment.comment_id}",
        )
    except Exception as exc:
        logger.warning("Could not save a reply notification: %s", type(exc).__name__)
        return None


def open_reminders(user):
    return Reminder.objects.filter(user=user, done_at__isnull=True)


def unread_count(user) -> int:
    """New replies plus reminders whose time has come. Shown in the top bar."""
    if not user.is_authenticated:
        return 0
    unread = Notification.objects.filter(user=user, read_at__isnull=True).count()
    due = open_reminders(user).filter(due_at__lte=timezone.now()).count()
    return unread + due


@dataclass
class Inbox:
    due: list[Reminder]
    upcoming: list[Reminder]
    notifications: list[Notification]

    @property
    def is_empty(self) -> bool:
        return not (self.due or self.upcoming or self.notifications)


def inbox(user) -> Inbox:
    now = timezone.now()
    reminders = list(open_reminders(user))
    return Inbox(
        due=[r for r in reminders if r.due_at <= now],
        upcoming=[r for r in reminders if r.due_at > now],
        notifications=list(Notification.objects.filter(user=user)[:INBOX_LENGTH]),
    )


def mark_read(user, notifications: list[Notification]) -> None:
    ids = [n.pk for n in notifications if n.read_at is None]
    if ids:
        Notification.objects.filter(user=user, pk__in=ids).update(read_at=timezone.now())


class TooManyReminders(Exception):
    pass


def add_reminder(user, *, text: str, due_at) -> Reminder:
    if open_reminders(user).count() >= MAX_OPEN_REMINDERS:
        raise TooManyReminders
    return Reminder.objects.create(user=user, text=text, due_at=due_at)


def finish_reminder(user, reminder_id: str) -> bool:
    """Mark one of this student's reminders done. False if it isn't theirs or doesn't exist."""
    if not ObjectId.is_valid(reminder_id):
        return False
    updated = open_reminders(user).filter(pk=ObjectId(reminder_id)).update(done_at=timezone.now())
    return updated == 1
