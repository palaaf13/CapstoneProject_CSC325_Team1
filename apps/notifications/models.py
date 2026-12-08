"""Alerts for a student: replies to their posts, and reminders they set themselves (RH-32).

Both are read on one page, /notifications/, and counted in the top bar. Nothing
is emailed: a reminder "goes off" when its time has passed and the student next
opens RamHub.
"""

from django.conf import settings
from django.db import models


class Notification(models.Model):
    """Something that happened that the student should know about."""

    class Kind(models.TextChoices):
        REPLY = "reply", "Reply to your post"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    kind = models.CharField(max_length=16, choices=Kind.choices)
    # Written when the alert is made, so the inbox is one query with no lookups.
    text = models.CharField(max_length=200)
    url = models.CharField(max_length=300)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "read_at"], name="notification_unread")]

    def __str__(self) -> str:
        return f"{self.user}: {self.text}"


class Reminder(models.Model):
    """A note a student asked to see again at a set time."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reminders"
    )
    text = models.CharField(max_length=140)
    due_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["due_at"]
        indexes = [models.Index(fields=["user", "done_at", "due_at"], name="reminder_open")]

    def __str__(self) -> str:
        return f"{self.user}: {self.text} at {self.due_at}"
