"""
Business logic for the feed. Views parse the request, call one of these, render.

Every write that touches someone's content checks ownership here, not in the
view, so no future caller can skip it. Moderation uses ``is_staff`` until the
custom User model brings real roles (Phase 2); ``can_moderate`` is the one
place to change when it does.
"""

from collections.abc import Iterable, Sequence
from datetime import timedelta

from bson import ObjectId
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q, QuerySet, Sum
from django.template.defaultfilters import filesizeformat
from django.utils import timezone

from apps.catalog import services as catalog
from apps.catalog.models import Course, Professor
from apps.notifications import services as notifications

from .attachments import CleanFile
from .forms import FeedQuery
from .models import Comment, NoteAttachment, Post, PostKind, Vote, VoteTarget

PAGE_SIZE = 20
# How many threads a professor or course page shows before "See all" links to the feed.
THREADS_SHOWN = 5


# -- permissions -----------------------------------------------------------
def can_moderate(user) -> bool:
    return bool(user.is_authenticated and user.is_staff)


def can_edit(user, post: Post) -> bool:
    return bool(user.is_authenticated and post.author_id == user.pk and not post.is_removed)


def can_remove(user, post: Post) -> bool:
    if post.is_removed or not user.is_authenticated:
        return False
    return post.author_id == user.pk or can_moderate(user)


def can_remove_comment(user, comment: Comment) -> bool:
    if comment.is_removed or not user.is_authenticated:
        return False
    return comment.author_id == user.pk or can_moderate(user)


def can_attach(user, post: Post | None, kind: str) -> bool:
    """Files go on Notes posts only, added by the post's author."""
    if kind != PostKind.NOTES or not user.is_authenticated:
        return False
    return post is None or can_edit(user, post)


def can_remove_attachment(user, post: Post) -> bool:
    if not user.is_authenticated:
        return False
    return post.author_id == user.pk or can_moderate(user)


def can_download(user, post: Post) -> bool:
    """Signed-in students only, and never from a removed post."""
    return bool(user.is_authenticated and not post.is_removed)


# -- reading ---------------------------------------------------------------
def _visible_posts() -> QuerySet[Post]:
    """Every post a reader should see. A removed post stays only while it has comments."""
    return Post.objects.filter(Q(is_removed=False) | Q(comment_count__gt=0)).select_related(
        "author", "professor", "course"
    )


def get_professor(slug: str) -> Professor | None:
    """The professor with this directory slug, or None."""
    if not slug:
        return None
    return Professor.objects.filter(slug=slug).first()


def get_course(code: str) -> Course | None:
    """The course with this code in URL form ("CSC-240"), or None."""
    if not code:
        return None
    return catalog.get_course_by_code(code)


def _about(posts: QuerySet[Post], professor: Professor | None, course: Course | None):
    # Filter on the resolved object, not professor__slug or course__code: those
    # would compile to a $lookup join across every post.
    if professor is not None:
        posts = posts.filter(professor=professor)
    if course is not None:
        posts = posts.filter(course=course)
    return posts


def feed_posts(
    query: FeedQuery, *, professor: Professor | None = None, course: Course | None = None
) -> QuerySet[Post]:
    """The feed for one set of filters, optionally narrowed to one professor or course."""
    posts = _about(_visible_posts(), professor, course)
    if query.kind:
        posts = posts.filter(kind=query.kind)
    if query.tag:
        posts = posts.filter(tags__contains=[query.tag])
    if query.q:
        posts = posts.filter(
            Q(title__icontains=query.q) | Q(body__icontains=query.q), is_removed=False
        )
    if query.sort == "top":
        return posts.order_by("-score", "-created_at")
    return posts.order_by("-created_at")


def threads_about(
    *, professor: Professor | None = None, course: Course | None = None
) -> tuple[list[Post], int]:
    """The newest threads about one professor or course, and how many there are in all."""
    if (professor is None) == (course is None):
        raise ValueError("Pass exactly one of professor or course.")
    posts = _about(_visible_posts(), professor, course).order_by("-created_at")
    return list(posts[:THREADS_SHOWN]), posts.count()


def get_post(post_id: str) -> Post | None:
    """The post with this id, or None for a missing or malformed id."""
    if not ObjectId.is_valid(post_id):
        return None
    posts = Post.objects.select_related("author", "professor", "course")
    return posts.filter(pk=ObjectId(post_id)).first()


def attachments_for(post: Post) -> list[NoteAttachment]:
    """A post's files, without their bytes: for listing, never for serving."""
    if not post.attachment_count:
        return []
    return list(NoteAttachment.objects.filter(post=post).defer("data").order_by("created_at"))


def attachment_for_download(user, post_id: str, attachment_id: str) -> NoteAttachment | None:
    """
    The file to send, or None when it doesn't exist or this person may not have it.

    "Not found" and "not allowed" look the same from outside on purpose, so the
    download URL can't be used to probe which files exist.
    """
    if not (ObjectId.is_valid(post_id) and ObjectId.is_valid(attachment_id)):
        return None
    post = get_post(post_id)
    if post is None or not can_download(user, post):
        return None
    return NoteAttachment.objects.filter(pk=ObjectId(attachment_id), post=post).first()


def votes_by(user, posts: Iterable[Post]) -> dict[ObjectId, int]:
    """{post id: +1/-1} for this user's votes on these posts. One query."""
    if not user.is_authenticated:
        return {}
    ids = [p.pk for p in posts]
    if not ids:
        return {}
    rows = Vote.objects.filter(
        user=user, target_type=VoteTarget.POST, target_id__in=ids
    ).values_list("target_id", "value")
    return dict(rows)


def comment_authors(post: Post) -> dict[ObjectId, object]:
    """{author id: user} for everyone who commented. One query for the whole thread."""
    ids = {c.author_id for c in post.comments}
    if not ids:
        return {}
    return {u.pk: u for u in get_user_model().objects.filter(pk__in=list(ids))}


def display_name(user) -> str:
    """How a person is named in the feed: their profile's display name, else username."""
    if user is None:
        return "A former student"
    return user.public_name


# -- attachments -----------------------------------------------------------
def storage_used(user) -> int:
    """Bytes this person has stored across all their attachments."""
    total = NoteAttachment.objects.filter(uploader=user).aggregate(total=Sum("size"))["total"]
    return total or 0


def check_attachment_allowance(user, files: Sequence[CleanFile], post: Post | None = None) -> None:
    """
    Raise ValidationError if storing these files would break a limit. Checked
    BEFORE anything is written, so a refused upload never leaves half a post.

    Limits (settings.NOTES_*): files per post, a per-person storage quota, and
    uploads per rolling 24 hours, so one account can't fill the shared database.
    """
    if not files:
        return
    existing = post.attachment_count if post is not None else 0
    max_files = settings.NOTES_MAX_FILES_PER_POST
    if existing + len(files) > max_files:
        left = max(max_files - existing, 0)
        raise ValidationError(
            f"A post can have at most {max_files} files"
            + (f"; you can add {left} more." if existing else ".")
        )
    since = timezone.now() - timedelta(hours=24)
    recent = NoteAttachment.objects.filter(uploader=user, created_at__gte=since).count()
    if recent + len(files) > settings.NOTES_DAILY_UPLOAD_LIMIT:
        raise ValidationError(
            f"You can upload {settings.NOTES_DAILY_UPLOAD_LIMIT} files a day. Try again tomorrow."
        )
    incoming = sum(f.size for f in files)
    if storage_used(user) + incoming > settings.NOTES_USER_QUOTA_BYTES:
        raise ValidationError(
            f"That would go over your {filesizeformat(settings.NOTES_USER_QUOTA_BYTES)} "
            "of file storage. Delete some older attachments first."
        )


def _recount_attachments(post: Post) -> None:
    post.attachment_count = NoteAttachment.objects.filter(post=post).count()
    Post.objects.filter(pk=post.pk).update(attachment_count=post.attachment_count)


def add_attachments(user, post: Post, files: Sequence[CleanFile]) -> list[NoteAttachment]:
    if not files:
        return []
    if not can_attach(user, post, post.kind):
        raise PermissionDenied("Only the author can attach files, and only to Notes posts.")
    check_attachment_allowance(user, files, post)
    saved = [
        NoteAttachment.objects.create(
            post=post,
            uploader=user,
            filename=f.filename,
            content_type=f.content_type,
            size=f.size,
            sha256=f.sha256,
            data=f.data,
        )
        for f in files
    ]
    _recount_attachments(post)
    return saved


def remove_attachment(user, post: Post, attachment_id: str) -> None:
    """Delete one file for good. The author or a moderator."""
    if not can_remove_attachment(user, post):
        raise PermissionDenied("You can only remove files from your own posts.")
    if not ObjectId.is_valid(attachment_id):
        raise NoteAttachment.DoesNotExist(attachment_id)
    deleted, _ = NoteAttachment.objects.filter(pk=ObjectId(attachment_id), post=post).delete()
    if not deleted:
        raise NoteAttachment.DoesNotExist(attachment_id)
    _recount_attachments(post)


# -- writing ---------------------------------------------------------------
def create_post(
    *,
    author,
    kind: str,
    title: str,
    body: str,
    tags: list[str],
    professor: Professor | None = None,
    course: Course | None = None,
    attachments: Sequence[CleanFile] = (),
) -> Post:
    """
    A new post, upvoted by its author. With `professor` or `course`, it is a
    thread on that page too. `attachments` (Notes posts only) are files that
    already passed ``attachments.clean_upload``.

    The author's upvote is a real Vote row, not a score that starts at 1, so
    their arrow shows as pressed, they can take it back like any other vote,
    and the score stays a recount of Vote rows.
    """
    if professor is not None and course is not None:
        raise ValueError("A post can be about a professor or a course, not both.")
    if attachments:
        if not can_attach(author, None, kind):
            raise PermissionDenied("Only Notes posts can have attachments.")
        check_attachment_allowance(author, attachments)
    post = Post.objects.create(
        author=author,
        kind=kind,
        title=title,
        body=body,
        tags=tags,
        professor=professor,
        course=course,
    )
    cast_vote(author, post, 1)
    add_attachments(author, post, attachments)
    return post


def edit_post(
    user,
    post: Post,
    *,
    kind: str,
    title: str,
    body: str,
    tags: list[str],
    attachments: Sequence[CleanFile] = (),
) -> Post:
    if not can_edit(user, post):
        raise PermissionDenied("Only the author can edit a post.")
    if post.attachment_count and kind != PostKind.NOTES:
        raise ValidationError("Remove this post's files before changing it from Notes.")
    if attachments:
        if not can_attach(user, post, kind):
            raise PermissionDenied("Only Notes posts can have attachments.")
        check_attachment_allowance(user, attachments, post)
    post.kind, post.title, post.body, post.tags = kind, title, body, tags
    post.edited_at = timezone.now()
    post.save(update_fields=["kind", "title", "body", "tags", "edited_at"])
    add_attachments(user, post, attachments)
    return post


def remove_post(user, post: Post) -> None:
    """Soft-delete: the thread survives, the content does not."""
    if not can_remove(user, post):
        raise PermissionDenied("You can only remove your own posts.")
    post.is_removed = True
    post.body = ""
    post.tags = []
    post.save(update_fields=["is_removed", "body", "tags"])
    # Files are deleted, not hidden: nothing taken down should linger in storage.
    NoteAttachment.objects.filter(post=post).delete()
    _recount_attachments(post)


def add_comment(user, post: Post, body: str) -> Comment:
    if post.is_removed:
        raise PermissionDenied("This post was removed and is closed to new comments.")
    comment = Comment(author_id=user.pk, body=body)
    post.comments.append(comment)
    post.comment_count = len(post.live_comments)
    post.save(update_fields=["comments", "comment_count"])
    notifications.notify_reply(post=post, comment=comment, replier_name=display_name(user))
    return comment


def remove_comment(user, post: Post, comment_id: str) -> None:
    comment = next((c for c in post.comments if str(c.comment_id) == comment_id), None)
    if comment is None:
        raise Comment.DoesNotExist(comment_id)
    if not can_remove_comment(user, comment):
        raise PermissionDenied("You can only remove your own comments.")
    comment.is_removed = True
    comment.body = ""
    post.comment_count = len(post.live_comments)
    post.save(update_fields=["comments", "comment_count"])


def cast_vote(user, post: Post, value: int) -> int:
    """
    Set this user's vote on a post to +1, -1, or 0 (none), and return the new score.

    The score is recounted from Vote rows rather than incremented, so a double
    click, a retried request or a race between two tabs can never drift it.
    """
    if post.is_removed:
        raise PermissionDenied("Removed posts cannot be voted on.")
    lookup = {"user": user, "target_type": VoteTarget.POST, "target_id": post.pk}
    if value == 0:
        Vote.objects.filter(**lookup).delete()
    else:
        Vote.objects.update_or_create(**lookup, defaults={"value": value})

    votes = Vote.objects.filter(target_type=VoteTarget.POST, target_id=post.pk)
    score = votes.filter(value=1).count() - votes.filter(value=-1).count()
    Post.objects.filter(pk=post.pk).update(score=score)
    post.score = score
    return score
