import csv
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.catalog.models import Course, Professor

pytestmark = pytest.mark.django_db

FIELDS = ["course_code", "course_title", "professor_name", "term", "supporting_crns"]


def report(tmp_path, rows):
    path = tmp_path / "links.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def row(**overrides):
    result = {
        "course_code": "CSC 325",
        "course_title": "Software Engineering",
        "professor_name": "Ada Lovelace",
        "term": "Fall 2026",
        "supporting_crns": "12345",
    }
    result.update(overrides)
    return result


def objects(make_course, make_professor):
    course = make_course(code="CSC 325", title="Software Engineering")
    professor = make_professor(first_name="Ada", last_name="Lovelace")
    return course, professor


def run(path, *args):
    output = StringIO()
    call_command("import_course_professors", "--file", str(path), *args, stdout=output)
    return output.getvalue()


def test_dry_run_does_not_change_relationships(tmp_path, make_course, make_professor):
    course, professor = objects(make_course, make_professor)
    run(report(tmp_path, [row()]))
    assert Course.objects.get(pk=course.pk).professor_ids == []
    assert Professor.objects.get(pk=professor.pk).course_ids == []


def test_apply_creates_both_sides(tmp_path, make_course, make_professor):
    course, professor = objects(make_course, make_professor)
    run(report(tmp_path, [row()]), "--apply")
    assert (
        Professor.objects.get(pk=professor.pk).pk in Course.objects.get(pk=course.pk).professor_ids
    )
    assert Course.objects.get(pk=course.pk).pk in Professor.objects.get(pk=professor.pk).course_ids


def test_existing_relationships_are_not_duplicated(tmp_path, make_course, make_professor):
    course, professor = objects(make_course, make_professor)
    course.professor_ids = [professor.pk]
    course.save(update_fields=["professor_ids"])
    professor.course_ids = [course.pk]
    professor.save(update_fields=["course_ids"])
    output = run(report(tmp_path, [row(), row()]), "--apply")
    course.refresh_from_db()
    professor.refresh_from_db()
    assert course.professor_ids == [professor.pk]
    assert professor.course_ids == [course.pk]
    assert "Already present: 1" in output


def test_ambiguous_course_is_skipped(tmp_path, make_course, make_professor):
    make_course(code="CSC 325", title="Software Engineering")
    make_course(code="CSC-325", title="Software Engineering")
    make_professor(first_name="Ada", last_name="Lovelace")
    output = run(report(tmp_path, [row()]))
    assert "course code and title matched multiple courses" in output
    assert "Skipped: 1" in output


def test_missing_course_is_skipped(tmp_path, make_professor):
    make_professor(first_name="Ada", last_name="Lovelace")
    output = run(report(tmp_path, [row()]))
    assert "course code and title did not match" in output


def test_ambiguous_professor_is_skipped(tmp_path, make_course, make_professor):
    make_course(code="CSC 325", title="Software Engineering")
    make_professor(first_name="Ada", last_name="Lovelace")
    make_professor(first_name="ADA", last_name="LOVELACE", slug="ada-lovelace-2")
    output = run(report(tmp_path, [row()]))
    assert "professor name matched multiple professors" in output


def test_missing_professor_is_skipped(tmp_path, make_course):
    make_course(code="CSC 325", title="Software Engineering")
    output = run(report(tmp_path, [row()]))
    assert "professor name did not match" in output


@pytest.mark.parametrize("bad_row", [row(course_code=""), row(term="")])
def test_invalid_csv_rows_are_rejected_before_import(
    tmp_path, make_course, make_professor, bad_row
):
    course, professor = objects(make_course, make_professor)
    with pytest.raises(CommandError, match="invalid"):
        run(report(tmp_path, [row(), bad_row]), "--apply")
    assert Course.objects.get(pk=course.pk).professor_ids == []
    assert Professor.objects.get(pk=professor.pk).course_ids == []


def test_unexpected_failure_rolls_back_whole_apply_batch(
    tmp_path, make_course, make_professor, monkeypatch
):
    from apps.catalog.management.commands import import_course_professors

    course1 = make_course(code="CSC 325", title="Software Engineering")
    professor1 = make_professor(first_name="Ada", last_name="Lovelace")
    course2 = make_course(code="CSC 326", title="Advanced Software Engineering")
    professor2 = make_professor(first_name="Grace", last_name="Hopper")
    path = report(
        tmp_path,
        [
            row(),
            row(
                course_code="CSC 326",
                course_title="Advanced Software Engineering",
                professor_name="Grace Hopper",
            ),
        ],
    )
    original = import_course_professors.link_course_and_professor
    calls = 0

    def fail_second(course, professor):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("unexpected write failure")
        original(course, professor)

    monkeypatch.setattr(import_course_professors, "link_course_and_professor", fail_second)
    with pytest.raises(CommandError, match="rolled back"):
        run(path, "--apply")
    assert Course.objects.get(pk=course1.pk).professor_ids == []
    assert Professor.objects.get(pk=professor1.pk).course_ids == []
    assert Course.objects.get(pk=course2.pk).professor_ids == []
    assert Professor.objects.get(pk=professor2.pk).course_ids == []
