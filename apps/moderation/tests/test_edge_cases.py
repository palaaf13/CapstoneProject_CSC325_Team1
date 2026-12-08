"""The unusual paths: damaged ids, missing content, and double submits."""

import pytest
from bson import ObjectId
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError

from apps.moderation import queue, services
from apps.moderation.models import ModAction, Report

pytestmark = pytest.mark.django_db

T = Report.TargetType
A = ModAction.Action


def perform(user, action, target_id, target_type=T.POST):
    return queue.perform(user, action=action, target_type=target_type, target_id=target_id)


def test_the_moderator_reads_the_title_and_the_body(post):
    post.body = "Full text"
    post.save()
    assert queue.full_text(services.target_for(post)) == f"{post.title}\n\nFull text"


def test_missing_content_still_has_a_label():
    assert queue.full_text(None) == ""
    assert queue.describe(T.POST, None).endswith("(no longer exists)")


def test_ratings_are_labelled_with_their_subject(course_rating, professor_rating):
    professor = professor_rating.professor
    assert queue.describe(T.COURSE_RATING, services.target_for(course_rating)) == (
        "Rating of CSC 240"
    )
    assert queue.describe(T.PROFESSOR_RATING, services.target_for(professor_rating)) == (
        f"Rating of {professor.first_name} {professor.last_name}"
    )


def test_ratings_show_in_the_queue(course_rating, professor_rating, make_report):
    make_report(course_rating)
    make_report(professor_rating)
    assert {i.target.obj.pk for i in queue.open_items()} == {course_rating.pk, professor_rating.pk}


def test_missing_content_can_be_dismissed_but_not_hidden(post, make_report, moderator):
    make_report(post)
    post_id = post.pk
    post.delete()
    with pytest.raises(queue.ActionNotAllowed):
        perform(moderator, A.HIDE, post_id)
    perform(moderator, A.DISMISS, post_id)
    assert Report.objects.get().status == Report.Status.DISMISSED
    assert queue.recent_actions()[0].target is None


def test_an_unknown_action_is_refused_and_not_logged(post, moderator):
    with pytest.raises(queue.ActionNotAllowed):
        perform(moderator, "explode", post.pk)
    assert not ModAction.objects.exists()


@pytest.mark.parametrize("bad_id", ["", "nope", "0" * 24])
@pytest.mark.parametrize("target_type", [T.POST, T.COURSE_RATING, T.PROFESSOR_RATING])
def test_damaged_ids_find_nothing(target_type, bad_id):
    assert services.find_target(target_type, bad_id) is None


@pytest.mark.parametrize("parent", [None, "nope", "0" * 24])
def test_a_comment_needs_its_own_post(comment, parent):
    assert services.find_target(T.COMMENT, str(comment.comment_id), parent) is None


def test_an_unknown_comment_finds_nothing(post):
    assert services.find_target(T.COMMENT, str(ObjectId()), str(post.pk)) is None


def test_only_known_content_can_be_reported(comment, reporter):
    with pytest.raises(TypeError):
        services.target_for(comment)  # no post given
    with pytest.raises(TypeError):
        services.target_for(reporter)


def test_signed_out_visitors_cannot_report(post):
    target = services.target_for(post)
    visitor = AnonymousUser()
    assert not services.has_reported(visitor, target)
    assert not services.can_report(visitor, target)
    with pytest.raises(PermissionDenied):
        services.file_report(visitor, target, reason="spam")


def test_a_second_report_that_races_the_first_is_counted_once(post, reporter, monkeypatch):
    def duplicate(**kwargs):
        raise IntegrityError("duplicate key")

    monkeypatch.setattr(Report.objects, "create", duplicate)
    with pytest.raises(services.AlreadyReported):
        services.file_report(reporter, services.target_for(post), reason="spam")


def test_a_racing_report_still_gets_a_friendly_page(client, post, reporter, monkeypatch):
    def raced(*args, **kwargs):
        raise services.AlreadyReported

    monkeypatch.setattr(services, "file_report", raced)
    client.force_login(reporter)
    response = client.post(f"/report/post/{post.pk}/", {"reason": "spam"}, follow=True)
    assert response.status_code == 200
    assert b"already reported" in response.content
