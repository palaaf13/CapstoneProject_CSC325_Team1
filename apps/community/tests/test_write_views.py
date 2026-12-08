"""Editing, removing and voting through the real pages, as the browser sends them."""

import pytest
from django.urls import reverse

from apps.community import services
from apps.community.models import Post

pytestmark = pytest.mark.django_db


@pytest.fixture
def author(make_user):
    return make_user("author")


@pytest.fixture
def post(make_post, author):
    return make_post("Original title", author=author, body="Original body", tags=["csc325"])


def url(name, post, *args):
    return reverse(f"community:{name}", args=[post.pk, *args])


def test_edit_page_starts_with_the_current_post(client, author, post):
    client.force_login(author)
    form = client.get(url("post_edit", post)).context["form"]
    assert form.initial["title"] == "Original title"
    assert form.initial["tags"] == "csc325"


def test_author_can_edit_a_post(client, author, post):
    client.force_login(author)
    data = {"kind": post.kind, "title": "New title", "body": "New body", "tags": "finals"}
    response = client.post(url("post_edit", post), data)
    assert response.url == url("post_detail", post)
    post.refresh_from_db()
    assert (post.title, post.body, post.tags) == ("New title", "New body", ["finals"])
    assert post.edited_at is not None


def test_an_invalid_edit_changes_nothing(client, author, post):
    client.force_login(author)
    response = client.post(url("post_edit", post), {"kind": post.kind, "title": "", "body": "x"})
    assert response.status_code == 200
    assert "title" in response.context["form"].errors
    post.refresh_from_db()
    assert post.title == "Original title"


def test_author_can_remove_a_post(client, author, post):
    client.force_login(author)
    assert client.post(url("post_remove", post)).url == url("post_detail", post)
    post.refresh_from_db()
    assert post.is_removed and post.body == "" and post.tags == []
    assert b"Original body" not in client.get(url("post_detail", post)).content


def test_a_removed_post_takes_no_comments_or_votes(client, author, post):
    services.remove_post(author, post)
    client.force_login(author)
    assert client.post(url("comment_create", post), {"body": "Late"}).status_code == 403
    assert client.post(url("post_vote", post), {"value": "1"}).status_code == 403
    post.refresh_from_db()
    assert post.comments == [] and post.score == 0


def test_an_empty_comment_is_refused(client, author, post):
    client.force_login(author)
    response = client.post(url("comment_create", post), {"body": "   "})
    assert response.status_code == 400
    assert "body" in response.context["comment_form"].errors
    assert Post.objects.get(pk=post.pk).comments == []


def test_comment_author_can_remove_it(client, author, post):
    comment = services.add_comment(author, post, "Please delete me")
    client.force_login(author)
    response = client.post(url("comment_remove", post, comment.comment_id))
    assert response.url == url("post_detail", post) + "#comments"
    post.refresh_from_db()
    assert post.comment_count == 0
    assert b"Please delete me" not in client.get(url("post_detail", post)).content


def test_a_stranger_cannot_remove_a_comment(client, author, post, make_user):
    comment = services.add_comment(author, post, "Mine")
    client.force_login(make_user("stranger"))
    assert client.post(url("comment_remove", post, comment.comment_id)).status_code == 403
    post.refresh_from_db()
    assert post.comment_count == 1 and post.comments[0].body == "Mine"


def test_removing_an_unknown_comment_is_404(client, author, post):
    client.force_login(author)
    missing = "0" * 24
    assert client.post(url("comment_remove", post, missing)).status_code == 404


@pytest.mark.parametrize("value", ["2", "-2", "abc", ""])
def test_a_bad_vote_is_refused(client, author, post, value):
    client.force_login(author)
    assert client.post(url("post_vote", post), {"value": value}).status_code == 400
    assert Post.objects.get(pk=post.pk).score == 0


def test_a_vote_without_javascript_returns_to_the_same_page(client, author, post):
    client.force_login(author)
    response = client.post(url("post_vote", post), {"value": "1", "next": "/feed/?sort=top"})
    assert response.url == "/feed/?sort=top"


@pytest.mark.parametrize("name", ["post_remove", "comment_create", "post_vote"])
def test_writes_do_not_run_from_a_plain_link(client, author, post, name):
    client.force_login(author)
    assert client.get(url(name, post)).status_code == 405
    assert not Post.objects.get(pk=post.pk).is_removed
