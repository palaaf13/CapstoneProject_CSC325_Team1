"""Audit Banner schedule rows against RamHub courses and professors.

This command is deliberately read-only: it writes CSV/JSON reports only and
never changes Course.professor_ids or Professor.course_ids.
"""

import csv
import json
import re
import string
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.catalog.models import Course, Professor

PREAMBLE_ROWS = 6


def normalize_title(value: str) -> str:
    """Fold case/spacing and ignore harmless punctuation while retaining words."""
    value = unicodedata.normalize("NFKC", value or "").casefold()
    return " ".join("".join(" " if char in string.punctuation else char for char in value).split())


def normalize_name(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def normalize_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").casefold())


HEADER_ALIASES = {
    "course_code": {"course", "coursecode", "courseid", "coursecatalog", "catalognumber"},
    "subject": {"subject", "subjectcode", "department", "dept", "prefix"},
    "number": {"coursenumber", "courseno", "number", "catalognumberonly"},
    "title": {"coursetitle", "title", "coursename", "catalogtitle"},
    "instructor": {
        "instructor",
        "instructorname",
        "faculty",
        "facultyname",
        "professor",
        "teacher",
    },
    "term": {"term", "semester", "academicterm", "termcode"},
    "crn": {"crn", "course reference number", "registrationnumber"},
}


def find_columns(headers: list[str]) -> dict[str, int]:
    normalized = [normalize_header(header) for header in headers]
    found: dict[str, int] = {}
    for field, aliases in HEADER_ALIASES.items():
        for index, header in enumerate(normalized):
            if header in {normalize_header(alias) for alias in aliases}:
                found[field] = index
                break
    if "number" not in found:
        raise CommandError("Banner CSV is missing the required Course Number column.")
    for field in ("title", "instructor", "term", "crn"):
        if field not in found:
            raise CommandError(f"Banner CSV is missing the required {field} column.")
    return found


def parse_instructor(value: str) -> tuple[str, str] | None:
    value = re.sub(r"\s*\(\s*Primary\s*\)\s*$", "", value or "", flags=re.IGNORECASE).strip()
    if "," not in value:
        return None
    last, first = (part.strip() for part in value.split(",", 1))
    if not first or not last:
        return None
    return first, last


class Command(BaseCommand):
    help = "Create read-only audit reports for Banner course-professor associations."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--output-dir",
            default=str(Path(settings.BASE_DIR) / "audit_reports"),
            help="Directory for audit reports (default: <project root>/audit_reports).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        source = Path(settings.BASE_DIR) / "banner_data.csv"
        if not source.is_file():
            raise CommandError(f"Banner export not found at {source}")
        rows, skipped, repeated_headers = self._read_rows(source)
        courses = list(Course.objects.all())
        professors = list(Professor.objects.all())
        results = self._audit(rows, courses, professors)
        output_dir = Path(options["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        self._write_reports(output_dir, results, skipped, repeated_headers)
        self.stdout.write(
            self.style.SUCCESS(
                f"Audited {len(rows)} valid Banner records ({skipped} invalid/footer rows and "
                f"{repeated_headers} repeated header rows ignored); "
                f"reports saved to {output_dir}"
            )
        )

    def _read_rows(self, path: Path) -> tuple[list[dict[str, str]], int, int]:
        with path.open("r", encoding="cp1252", newline="") as source:
            reader = csv.reader(source)
            for _ in range(PREAMBLE_ROWS):
                next(reader, None)
            try:
                headers = next(reader)
            except StopIteration as exc:
                raise CommandError(
                    "Banner CSV has no header row after its six preamble rows."
                ) from exc
            columns = find_columns(headers)
            header_signature = self._header_signature(headers)
            rows, skipped, repeated_headers = [], 0, 0
            for raw in reader:
                if self._header_signature(raw) == header_signature:
                    repeated_headers += 1
                    continue
                raw += [""] * max(0, len(headers) - len(raw))
                row = {
                    field: raw[index].strip()
                    for field, index in columns.items()
                    if index < len(raw)
                }
                if not all(row.get(field, "") for field in ("title", "instructor", "term", "crn")):
                    skipped += 1
                    continue
                row["course_number"] = row.get("number", "")
                if not row["course_number"]:
                    skipped += 1
                    continue
                rows.append(row)
        return rows, skipped, repeated_headers

    @staticmethod
    def _header_signature(row: list[str]) -> tuple[str, ...]:
        normalized = [normalize_header(cell) for cell in row]
        while normalized and not normalized[-1]:
            normalized.pop()
        return tuple(normalized)

    def _audit(
        self, rows: list[dict[str, str]], courses: list[Course], professors: list[Professor]
    ) -> dict[str, Any]:
        courses_by_key: dict[tuple[str, str], list[Course]] = defaultdict(list)
        for course in courses:
            number_match = re.search(r"\d+", course.code)
            if number_match:
                number = str(int(number_match.group()))
                courses_by_key[(number, normalize_title(course.title))].append(course)
        professors_by_key: dict[tuple[str, str], list[Professor]] = defaultdict(list)
        for professor in professors:
            professors_by_key[
                (normalize_name(professor.first_name), normalize_name(professor.last_name))
            ].append(professor)

        unmatched_courses, unmatched_professors, ambiguous = [], [], []
        associations: dict[tuple[Any, Any], dict[str, Any]] = {}
        matched_courses = matched_professors = 0
        for row in rows:
            number_match = re.search(r"\d+", row["course_number"])
            number = str(int(number_match.group())) if number_match else ""
            title = normalize_title(row["title"])
            course_matches = courses_by_key.get((number, title), []) if number else []
            course = course_matches[0] if len(course_matches) == 1 else None
            if len(course_matches) == 1:
                matched_courses += 1
            elif len(course_matches) > 1:
                ambiguous.append(
                    self._issue(
                        "course",
                        row,
                        course_matches,
                        "Multiple courses share the exact numeric course number and normalized title.",
                    )
                )
            else:
                unmatched_courses.append(
                    self._issue(
                        "course",
                        row,
                        [],
                        "No exact numeric course number and normalized title match.",
                    )
                )

            parsed = parse_instructor(row["instructor"])
            professor_matches = (
                professors_by_key.get((normalize_name(parsed[0]), normalize_name(parsed[1])), [])
                if parsed
                else []
            )
            professor = professor_matches[0] if len(professor_matches) == 1 else None
            if len(professor_matches) == 1:
                matched_professors += 1
            elif len(professor_matches) > 1:
                ambiguous.append(
                    self._issue(
                        "professor",
                        row,
                        professor_matches,
                        "Multiple professors share the exact normalized name.",
                    )
                )
            else:
                reason = (
                    "Instructor is not in Last, First format."
                    if not parsed
                    else "No exact normalized professor name match."
                )
                unmatched_professors.append(self._issue("professor", row, [], reason))

            if course and professor:
                key = (course.pk, professor.pk)
                association = associations.setdefault(
                    key,
                    {
                        "course_code": course.code,
                        "course_title": course.title,
                        "professor_name": professor.full_name,
                        "terms": set(),
                        "crns": set(),
                    },
                )
                association["terms"].add(row["term"])
                association["crns"].add(row["crn"])

        return {
            "records_processed": len(rows),
            "matched_courses": matched_courses,
            "unmatched_courses": len(unmatched_courses),
            "ambiguous_courses": sum(x["match_type"] == "course" for x in ambiguous),
            "matched_professors": matched_professors,
            "unmatched_professors": len(unmatched_professors),
            "ambiguous_professors": sum(x["match_type"] == "professor" for x in ambiguous),
            "proposed_unique_associations": len(associations),
            "unmatched_course_rows": unmatched_courses,
            "unmatched_professor_rows": unmatched_professors,
            "ambiguous_rows": ambiguous,
            "associations": list(associations.values()),
        }

    @staticmethod
    def _issue(kind: str, row: dict[str, str], matches: list[Any], reason: str) -> dict[str, str]:
        return {
            "match_type": kind,
            "course_number": row["course_number"],
            "course_title": row["title"],
            "instructor": row["instructor"],
            "term": row["term"],
            "crn": row["crn"],
            "candidates": " | ".join(
                (f"{match.code}: {match.title}" if kind == "course" else match.full_name)
                for match in matches
            ),
            "reason": reason,
        }

    def _write_reports(
        self, output_dir: Path, results: dict[str, Any], skipped: int, repeated_headers: int
    ) -> None:
        summary_keys = (
            "records_processed",
            "matched_courses",
            "unmatched_courses",
            "ambiguous_courses",
            "matched_professors",
            "unmatched_professors",
            "ambiguous_professors",
            "proposed_unique_associations",
        )
        summary = {key: results[key] for key in summary_keys}
        summary["invalid_rows_ignored"] = skipped
        summary["repeated_header_rows_skipped"] = repeated_headers
        (output_dir / "audit_summary.json").write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
        self._write_csv(
            output_dir / "proposed_course_professor_links.csv",
            (
                {
                    "course_code": row["course_code"],
                    "course_title": row["course_title"],
                    "professor_name": row["professor_name"],
                    "term": "; ".join(sorted(row["terms"])),
                    "supporting_crns": "; ".join(sorted(row["crns"])),
                }
                for row in results["associations"]
            ),
            ["course_code", "course_title", "professor_name", "term", "supporting_crns"],
        )
        fields = ["course_number", "course_title", "instructor", "term", "crn", "reason"]
        self._write_csv(
            output_dir / "unmatched_courses.csv", results["unmatched_course_rows"], fields
        )
        self._write_csv(
            output_dir / "unmatched_professors.csv", results["unmatched_professor_rows"], fields
        )
        self._write_csv(
            output_dir / "ambiguous_matches.csv",
            results["ambiguous_rows"],
            ["match_type", *fields, "candidates"],
        )

    @staticmethod
    def _write_csv(path: Path, rows, fields: list[str]) -> None:
        with path.open("w", encoding="utf-8-sig", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
