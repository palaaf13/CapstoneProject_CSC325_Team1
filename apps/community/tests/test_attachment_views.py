"""Attaching, downloading and removing Notes files through the real pages."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.community import services
from apps.community.attachments import clean_bytes
from apps.community.models import NoteAttachment, Post, PostKind

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n"


def pdf(name="week1.pdf"):
    return SimpleUploadedFile(name, PDF, content_type="application/pdf")


@pytest.fixture
def author(make_user):
    return make_user("author")


@pytest.fixture
def notes_post(author):
    return services.create_post(
        author=author,
        kind=PostKind.NOTES,
        title="CSC 325 notes",
        body="",
        tags=[],
        attachments=[clean_bytes("week1.pdf", PDF)],
    )


def download_url(post, attachment):
    return reverse("community:attachment_download", args=[post.pk, attachment.pk])


def test_a_notes_post_can_be_created_with_files(client, author):
    client.force_login(author)
    data = {"kind": "notes", "title": "Exam review", "body": "", "tags": "", "attachments": [pdf()]}
    response = client.post(reverse("community:post_create"), data)
    post = Post.objects.get(title="Exam review")
    assert response.url == reverse("community:post_detail", args=[post.pk])
    assert post.attachment_count == 1
    assert NoteAttachment.objects.get(post=post).filename == "week1.pdf"


def test_files_are_refused_on_other_post_types(client, author):
    client.force_login(author)
    data = {"kind": "discussion", "title": "Hi", "body": "", "attachments": [pdf()]}
    response = client.post(reverse("community:post_create"), data)
    assert response.status_code == 200
    assert "attachments" in response.context["form"].errors
    assert not Post.objects.exists()


def test_a_disguised_file_is_refused_and_nothing_is_saved(client, author):
    client.force_login(author)
    fake = SimpleUploadedFile(
        "notes.pdf", b"<script>alert(1)</script>", content_type="application/pdf"
    )
    data = {"kind": "notes", "title": "Hi", "body": "", "attachments": [fake]}
    response = client.post(reverse("community:post_create"), data)
    assert "attachments" in response.context["form"].errors
    assert not Post.objects.exists() and not NoteAttachment.objects.exists()


def test_downloads_are_forced_and_locked_down(client, author, notes_post, make_user):
    client.force_login(make_user("reader"))
    attachment = NoteAttachment.objects.get(post=notes_post)
    response = client.get(download_url(notes_post, attachment))
    assert response.status_code == 200
    assert response.content == PDF
    assert response["Content-Disposition"].startswith("attachment;")
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in response["Content-Security-Policy"]
    assert "no-store" in response["Cache-Control"]


def test_signed_out_visitors_cannot_download(client, notes_post):
    attachment = NoteAttachment.objects.get(post=notes_post)
    response = client.get(download_url(notes_post, attachment))
    assert response.status_code == 302
    assert "next=" in response.url


def test_a_file_cannot_be_fetched_through_another_post(client, author, notes_post, make_post):
    client.force_login(author)
    other = make_post("Unrelated", author=author)
    attachment = NoteAttachment.objects.get(post=notes_post)
    assert client.get(download_url(other, attachment)).status_code == 404


def test_removing_a_post_deletes_its_files(client, author, notes_post):
    attachment = NoteAttachment.objects.get(post=notes_post)
    services.remove_post(author, notes_post)
    assert not NoteAttachment.objects.exists()
    client.force_login(author)
    assert client.get(download_url(notes_post, attachment)).status_code == 404


def test_only_the_author_or_a_moderator_can_delete_a_file(client, notes_post, make_user):
    attachment = NoteAttachment.objects.get(post=notes_post)
    url = reverse("community:attachment_remove", args=[notes_post.pk, attachment.pk])
    client.force_login(make_user("stranger"))
    assert client.post(url).status_code == 403
    client.force_login(make_user("mod", is_staff=True))
    client.post(url)
    notes_post.refresh_from_db()
    assert notes_post.attachment_count == 0 and not NoteAttachment.objects.exists()


def test_the_per_post_limit_is_enforced(client, author, notes_post, settings):
    settings.NOTES_MAX_FILES_PER_POST = 1
    client.force_login(author)
    data = {"kind": "notes", "title": "CSC 325 notes", "body": "", "attachments": [pdf("w2.pdf")]}
    response = client.post(reverse("community:post_edit", args=[notes_post.pk]), data)
    assert "attachments" in response.context["form"].errors
    assert NoteAttachment.objects.count() == 1


def test_the_storage_quota_is_enforced(author, settings):
    settings.NOTES_USER_QUOTA_BYTES = len(PDF)
    services.create_post(
        author=author,
        kind="notes",
        title="a",
        body="",
        tags=[],
        attachments=[clean_bytes("a.pdf", PDF)],
    )
    with pytest.raises(Exception, match="storage"):
        services.create_post(
            author=author,
            kind="notes",
            title="b",
            body="",
            tags=[],
            attachments=[clean_bytes("b.pdf", PDF)],
        )
    assert Post.objects.filter(title="b").count() == 0


def test_a_post_with_files_must_stay_notes(client, author, notes_post):
    client.force_login(author)
    data = {"kind": "discussion", "title": "CSC 325 notes", "body": ""}
    response = client.post(reverse("community:post_edit", args=[notes_post.pk]), data)
    assert "kind" in response.context["form"].errors


def test_the_feed_row_shows_a_file_count(client, notes_post):
    assert b"1 file" in client.get(reverse("community:feed") + "?kind=notes").content
