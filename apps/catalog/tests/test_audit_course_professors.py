import csv
import json
from io import StringIO

import pytest
from django.conf import settings
from django.core.management import call_command

from apps.catalog.models import Course, Professor

pytestmark = pytest.mark.django_db


def banner_csv(tmp_path, rows, *, headers=None):
    headers = headers or ["Title", "Course Number", "Section", "CRN", "Term", "Instructor"]
    path = tmp_path / "banner_data.csv"
    with path.open("w", encoding="cp1252", newline="") as stream:
        writer = csv.writer(stream)
        for index in range(6):
            writer.writerow([f"Banner preamble {index + 1}"])
        writer.writerow(headers)
        writer.writerows(rows)
    return path


def run_audit(monkeypatch, source, output_dir):
    monkeypatch.setattr(settings, "BASE_DIR", source.parent)
    call_command("audit_course_professors", "--output-dir", str(output_dir), stdout=StringIO())


def make_course(code="CSC 240", title="Data Structures"):
    return Course.objects.create(code=code, title=title, department="Computer Science")


def make_professor(first="Ada", last="Lovelace"):
    return Professor.objects.create(
        slug=f"{first}-{last}".lower(),
        first_name=first,
        last_name=last,
        department="Computer Science",
    )


def test_skips_six_preamble_rows_and_matches_exact_normalized_course(monkeypatch, tmp_path):
    course = make_course(title="Data-Structures: An Intro")
    professor = make_professor()
    source = banner_csv(
        tmp_path,
        [
            [
                "  DATA   STRUCTURES, an intro! ",
                "240",
                "01",
                "12345",
                "Fall 2026",
                "Lovelace, ADA (Primary)",
            ]
        ],
    )

    run_audit(monkeypatch, source, tmp_path / "reports")

    summary = json.loads((tmp_path / "reports/audit_summary.json").read_text(encoding="utf-8"))
    assert summary["records_processed"] == 1
    assert summary["matched_courses"] == summary["matched_professors"] == 1
    assert summary["proposed_unique_associations"] == 1
    assert Course.objects.get(pk=course.pk).professor_ids == []
    assert Professor.objects.get(pk=professor.pk).course_ids == []


def test_ignores_invalid_footer_rows(monkeypatch, tmp_path):
    make_course()
    source = banner_csv(
        tmp_path,
        [
            ["Data Structures", "240", "01", "123", "Fall", "Lovelace, Ada"],
            ["", "", "", "", "", ""],
        ],
    )
    run_audit(monkeypatch, source, tmp_path / "reports")
    summary = json.loads((tmp_path / "reports/audit_summary.json").read_text(encoding="utf-8"))
    assert summary["records_processed"] == 1
    assert summary["invalid_rows_ignored"] == 1
    assert summary["repeated_header_rows_skipped"] == 0


def test_unmatched_and_ambiguous_course_matches(monkeypatch, tmp_path):
    make_course()
    Course.objects.create(
        code="BIO 240", title="Data Structures", department="Biology", professor_ids=[]
    )
    make_professor()
    source = banner_csv(
        tmp_path,
        [
            ["Data Structures", "240", "01", "1", "Fall", "Lovelace, Ada"],
            ["Different Title", "241", "01", "2", "Fall", "Lovelace, Ada"],
        ],
    )
    run_audit(monkeypatch, source, tmp_path / "reports")
    summary = json.loads((tmp_path / "reports/audit_summary.json").read_text(encoding="utf-8"))
    assert summary["ambiguous_courses"] == 1
    assert summary["unmatched_courses"] == 1
    with (tmp_path / "reports/ambiguous_matches.csv").open(
        encoding="utf-8-sig", newline=""
    ) as stream:
        assert next(csv.DictReader(stream))["match_type"] == "course"


def test_unmatched_and_ambiguous_professor_matches(monkeypatch, tmp_path):
    make_course()
    make_professor()
    Professor.objects.create(
        slug="ada-lovelace-2", first_name="ADA", last_name="LOVELACE", department="Mathematics"
    )
    source = banner_csv(
        tmp_path,
        [
            ["Data Structures", "240", "01", "1", "Fall", "Lovelace, Ada (Primary)"],
            ["Data Structures", "240", "02", "2", "Fall", "Nobody, N."],
        ],
    )
    run_audit(monkeypatch, source, tmp_path / "reports")
    summary = json.loads((tmp_path / "reports/audit_summary.json").read_text(encoding="utf-8"))
    assert summary["ambiguous_professors"] == 1
    assert summary["unmatched_professors"] == 1


def test_deduplicates_course_professor_links_across_sections(monkeypatch, tmp_path):
    course, professor = make_course(), make_professor()
    source = banner_csv(
        tmp_path,
        [
            ["Data Structures", "240", "01", "1", "Fall 2026", "Lovelace, Ada"],
            ["Data Structures", "240", "02", "2", "Fall 2026", "Lovelace, Ada"],
            ["Data Structures", "240", "01", "3", "Spring 2027", "Lovelace, Ada"],
        ],
    )
    run_audit(monkeypatch, source, tmp_path / "reports")
    summary = json.loads((tmp_path / "reports/audit_summary.json").read_text(encoding="utf-8"))
    assert summary["proposed_unique_associations"] == 1
    with (tmp_path / "reports/proposed_course_professor_links.csv").open(
        encoding="utf-8-sig", newline=""
    ) as stream:
        link = next(csv.DictReader(stream))
    assert link["supporting_crns"] == "1; 2; 3"
    assert link["term"] == "Fall 2026; Spring 2027"
    assert Course.objects.get(pk=course.pk).professor_ids == []
    assert Professor.objects.get(pk=professor.pk).course_ids == []


def test_course_number_100_matches_number_and_title_without_subject(monkeypatch, tmp_path):
    course = make_course(code="ANTH 100", title="Introduction to Anthropology")
    make_professor("Tricia", "Deonarine")
    source = banner_csv(
        tmp_path,
        [
            [
                "Introduction to Anthropology",
                "100",
                "1",
                "95175",
                "Fall 2026",
                "Deonarine, Tricia (Primary)",
            ]
        ],
    )
    run_audit(monkeypatch, source, tmp_path / "reports")
    summary = json.loads((tmp_path / "reports/audit_summary.json").read_text(encoding="utf-8"))
    assert summary["matched_courses"] == 1
    assert summary["proposed_unique_associations"] == 1
    assert Course.objects.get(pk=course.pk).professor_ids == []


def test_course_number_alone_does_not_match_without_title(monkeypatch, tmp_path):
    make_course(code="ANTH 100", title="Introduction to Anthropology")
    make_professor("Tricia", "Deonarine")
    source = banner_csv(
        tmp_path, [["Wrong Title", "100", "1", "95175", "Fall 2026", "Deonarine, Tricia"]]
    )
    run_audit(monkeypatch, source, tmp_path / "reports")
    summary = json.loads((tmp_path / "reports/audit_summary.json").read_text(encoding="utf-8"))
    assert summary["unmatched_courses"] == 1
    assert summary["proposed_unique_associations"] == 0


def test_skips_repeated_banner_headers_and_counts_them_separately(monkeypatch, tmp_path):
    make_course()
    repeated_header = ["Title", "Course Number", "Section", "CRN", "Term", "Instructor"]
    source = banner_csv(
        tmp_path,
        [
            ["Data Structures", "240", "01", "123", "Fall", "Lovelace, Ada"],
            repeated_header,
            ["", "", "", "", "", ""],
        ],
    )
    run_audit(monkeypatch, source, tmp_path / "reports")
    summary = json.loads((tmp_path / "reports/audit_summary.json").read_text(encoding="utf-8"))
    assert summary["records_processed"] == 1
    assert summary["invalid_rows_ignored"] == 1
    assert summary["repeated_header_rows_skipped"] == 1
