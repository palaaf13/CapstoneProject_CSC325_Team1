"""
Forms for the feed. Nothing in views.py reads request.GET or request.POST directly.

The feed's query-string form is lenient, like the directories': a bookmarked URL
with a stale sort or a junk page number falls back to the default instead of
returning a 400. The write forms are strict.
"""

import re
from typing import NamedTuple

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.template.defaultfilters import filesizeformat

from .attachments import ACCEPT_ATTR, clean_upload
from .models import MAX_TAG_LENGTH, MAX_TAGS, Comment, Post, PostKind

SORTS = {"new": "Newest", "top": "Top"}
MAX_QUERY_LENGTH = 100


def normalize_tag(raw: str) -> str:
    """'#Study Group!' -> 'study-group'. Lowercase letters, digits and hyphens only."""
    tag = raw.strip().lower().lstrip("#")
    tag = re.sub(r"\s+", "-", tag)
    tag = re.sub(r"[^a-z0-9-]", "", tag)
    return tag.strip("-")[:MAX_TAG_LENGTH]


class FeedQuery(NamedTuple):
    q: str
    kind: str
    tag: str
    sort: str
    page: int
    # A professor's directory slug, or a course code in URL form ("CSC-240"):
    # the feed narrowed to threads about that professor or course.
    professor: str = ""
    course: str = ""


class FeedQueryForm(forms.Form):
    q = forms.CharField(required=False, max_length=MAX_QUERY_LENGTH, strip=True)
    kind = forms.CharField(required=False, max_length=20)
    tag = forms.CharField(required=False, max_length=MAX_TAG_LENGTH + 1)
    sort = forms.CharField(required=False, max_length=10)
    page = forms.IntegerField(required=False, min_value=1, max_value=10_000)
    professor = forms.SlugField(required=False, max_length=120)
    course = forms.CharField(required=False, max_length=16, strip=True)

    def to_query(self) -> FeedQuery:
        """Validated values, with anything invalid replaced by its default."""
        # cleaned_data keeps every field that passed, so one bad parameter only
        # resets itself, not the whole query.
        self.is_valid()
        data = self.cleaned_data
        kind = data.get("kind") or ""
        sort = data.get("sort") or "new"
        return FeedQuery(
            q=data.get("q") or "",
            kind=kind if kind in PostKind.values else "",
            tag=normalize_tag(data.get("tag") or ""),
            sort=sort if sort in SORTS else "new",
            page=data.get("page") or 1,
            professor=data.get("professor") or "",
            course=data.get("course") or "",
        )


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """A file field that takes several files, as in Django's docs. Cleans to a list."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput(attrs={"accept": ACCEPT_ATTR}))
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        files = data if isinstance(data, (list, tuple)) else [data]
        return [super(MultipleFileField, self).clean(f, initial) for f in files if f]


class PostForm(forms.Form):
    # RadioSelect, not the default <select>: the template draws one chip per
    # choice, and iterating a <select> yields loose <option>s that submit nothing.
    kind = forms.ChoiceField(
        choices=PostKind.choices,
        initial=PostKind.DISCUSSION,
        widget=forms.RadioSelect,
        error_messages={"required": "Pick a post type."},
    )
    title = forms.CharField(max_length=Post._meta.get_field("title").max_length, strip=True)
    body = forms.CharField(
        required=False,
        max_length=Post._meta.get_field("body").max_length,
        widget=forms.Textarea(attrs={"rows": 8}),
    )
    tags = forms.CharField(
        required=False,
        max_length=200,
        help_text=f"Up to {MAX_TAGS}, separated by commas — e.g. csc325, study-group",
    )
    attachments = MultipleFileField(
        required=False,
        label="Attach files",
        help_text=(
            "Notes posts only. PDF, images, .txt/.md, .docx or .pptx — up to "
            f"{filesizeformat(settings.NOTES_MAX_FILE_BYTES)} per upload. Photos have "
            "their location and camera details removed."
        ),
    )

    def __init__(self, *args, has_attachments: bool = False, **kwargs):
        # On the edit page: the post already has files, so it must stay Notes.
        self.has_attachments = has_attachments
        super().__init__(*args, **kwargs)

    def clean_attachments(self):
        """Every file checked by attachments.clean_upload; returns CleanFile objects."""
        files = self.cleaned_data.get("attachments") or []
        if not files:
            return []
        if len(files) > settings.NOTES_MAX_FILES_PER_POST:
            raise ValidationError(f"Attach at most {settings.NOTES_MAX_FILES_PER_POST} files.")
        if sum(f.size or 0 for f in files) > settings.NOTES_MAX_REQUEST_BYTES:
            raise ValidationError(
                "Those files add up to more than "
                f"{filesizeformat(settings.NOTES_MAX_REQUEST_BYTES)}. "
                "Attach fewer at a time — you can add more by editing the post."
            )
        cleaned, errors = [], []
        for f in files:
            try:
                cleaned.append(clean_upload(f))
            except ValidationError as error:
                errors.extend(error.messages)
        if errors:
            raise ValidationError(errors)
        return cleaned

    def clean(self):
        data = super().clean()
        kind = data.get("kind")
        if data.get("attachments") and kind and kind != PostKind.NOTES:
            self.add_error("attachments", "Only Notes posts can have files. Pick “Notes” above.")
        if self.has_attachments and kind and kind != PostKind.NOTES:
            self.add_error("kind", "This post has files, so it has to stay a Notes post.")
        return data

    def clean_tags(self) -> list[str]:
        tags: list[str] = []
        for raw in (self.cleaned_data.get("tags") or "").split(","):
            tag = normalize_tag(raw)
            if tag and tag not in tags:
                tags.append(tag)
        if len(tags) > MAX_TAGS:
            raise forms.ValidationError(f"Use at most {MAX_TAGS} tags.")
        return tags


class CommentForm(forms.Form):
    body = forms.CharField(
        max_length=Comment._meta.get_field("body").max_length,
        strip=True,
        widget=forms.Textarea(attrs={"rows": 3}),
        error_messages={"required": "Write something before posting a comment."},
    )


class VoteForm(forms.Form):
    """+1, -1, or 0 to take a vote back."""

    value = forms.TypedChoiceField(choices=[("1", "Up"), ("-1", "Down"), ("0", "None")], coerce=int)
    # Where a no-JavaScript vote returns to. Checked against the host in the view.
    next = forms.CharField(required=False, max_length=500)
