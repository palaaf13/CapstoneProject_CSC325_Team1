"""
The community feed: posts, the comments embedded inside them, and votes.

Three MongoDB decisions shape this file (see CLAUDE.md):

1. Comments are EMBEDDED in their Post (``EmbeddedModelArrayField``), not a
   collection of their own. A thread is always read together with its post, so
   one document read renders the whole page. The cost is that embedded fields
   cannot be filtered on, and two comments saved at the same instant can race
   (last writer wins) — acceptable at campus scale, revisit if it bites.
2. ``score`` and ``comment_count`` are denormalized onto the Post so the feed
   can sort and render rows without touching Vote or unpacking every thread.
   ``services`` keeps them in step; nothing else should write them.
3. A post may be about one professor (``Post.professor``) or one course
   (``Post.course``) — never both. These are real ForeignKeys because each is
   an independent record, and they are the entity link from CLAUDE.md's data
   model. Posts with neither are general feed posts. ``services.create_post``
   enforces "at most one"; club and job links will join the same rule.
4. Votes are their own collection keyed on (user, target_type, target_id), as
   in CLAUDE.md's data model, so the same table can carry comment votes later.

5. Files attached to Notes posts live in their own collection
   (``NoteAttachment``), never inside the Post: a post document is read on every
   feed page, and file bytes must only be loaded by the download view. Always
   query attachments with ``.defer("data")`` unless you are serving the file.
   ``attachment_count`` is denormalized onto the Post like ``comment_count``.

User content is soft-deleted (``is_removed``) so thread structure survives.
Attachments are the exception: removing one, or the post it belongs to, deletes
the stored file outright, so nothing a student took down lingers in the database.
"""

from bson import ObjectId
from django.conf import settings
from django.db import models
from django.utils import timezone
from django_mongodb_backend.fields import ArrayField, EmbeddedModelArrayField, ObjectIdField
from django_mongodb_backend.models import EmbeddedModel

MAX_TAGS = 5
MAX_TAG_LENGTH = 24


class PostKind(models.TextChoices):
    DISCUSSION = "discussion", "Discussion"
    QUESTION = "question", "Question"
    NOTES = "notes", "Notes"


class Comment(EmbeddedModel):
    """One comment, stored inside its Post. Flat for now — no replies."""

    # Embedded models have no primary key, so each comment carries its own id
    # for links (#comment-<id>) and for deleting one comment out of the array.
    # Not named `id`: Django reserves that name for primary keys (models.E004).
    comment_id = ObjectIdField(default=ObjectId)
    # An id rather than a ForeignKey: embedded models cannot hold one. The
    # service resolves ids to users in a single query when rendering a thread.
    author_id = ObjectIdField()
    body = models.TextField(max_length=2000)
    created_at = models.DateTimeField(default=timezone.now)
    is_removed = models.BooleanField(default=False)

    def __str__(self) -> str:
        return f"Comment {self.comment_id}"


class Post(models.Model):
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="posts"
    )
    kind = models.CharField(max_length=20, choices=PostKind.choices, default=PostKind.DISCUSSION)
    title = models.CharField(max_length=200)
    body = models.TextField(max_length=5000, blank=True)
    tags = ArrayField(models.CharField(max_length=MAX_TAG_LENGTH), default=list, blank=True)
    # What the thread is about: at most one of these. Both null for a general
    # feed post. SET_NULL so a professor or course leaving the directory never
    # deletes students' threads.
    professor = models.ForeignKey(
        "catalog.Professor",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="posts",
    )
    course = models.ForeignKey(
        "catalog.Course",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="posts",
    )
    comments = EmbeddedModelArrayField(Comment, default=list, blank=True)

    # Denormalized — written only by services.py.
    score = models.IntegerField(default=0)
    comment_count = models.PositiveIntegerField(default=0)
    attachment_count = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(default=timezone.now)
    edited_at = models.DateTimeField(null=True, blank=True)
    is_removed = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["-created_at"], name="community_post_new_idx"),
            models.Index(fields=["-score", "-created_at"], name="community_post_top_idx"),
            models.Index(fields=["professor", "-created_at"], name="community_post_prof_idx"),
            models.Index(fields=["course", "-created_at"], name="community_post_course_idx"),
        ]

    def __str__(self) -> str:
        return self.title

    @property
    def live_comments(self) -> list[Comment]:
        return [c for c in self.comments if not c.is_removed]


class NoteAttachment(models.Model):
    """
    One file attached to a Notes post. The bytes are stored here, in MongoDB,
    because the site runs serverless with no disk to write to.

    Everything in this row was produced by ``attachments.clean_upload``: the
    name is sanitized, the type was detected from the bytes, and images were
    re-encoded without their metadata. Nothing here is taken from the browser.
    """

    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name="attachments")
    uploader = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="note_attachments"
    )
    filename = models.CharField(max_length=100)
    content_type = models.CharField(max_length=120)
    size = models.PositiveIntegerField()
    # Lets a moderator find every copy of a file that was taken down.
    sha256 = models.CharField(max_length=64)
    data = models.BinaryField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["post", "created_at"], name="community_att_post_idx"),
            models.Index(fields=["uploader", "-created_at"], name="community_att_user_idx"),
            models.Index(fields=["sha256"], name="community_att_sha_idx"),
        ]

    def __str__(self) -> str:
        return self.filename

    @property
    def kind_label(self) -> str:
        from .attachments import LABEL_BY_CONTENT_TYPE

        return LABEL_BY_CONTENT_TYPE.get(self.content_type, "File")


class VoteTarget(models.TextChoices):
    POST = "post", "Post"


class Vote(models.Model):
    """One person's up (+1) or down (-1) vote on one thing. No row means no vote."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    target_type = models.CharField(max_length=20, choices=VoteTarget.choices)
    target_id = ObjectIdField()
    value = models.SmallIntegerField(choices=[(1, "Up"), (-1, "Down")])

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "target_type", "target_id"], name="community_vote_once"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user_id} {self.value:+d} {self.target_type}:{self.target_id}"
