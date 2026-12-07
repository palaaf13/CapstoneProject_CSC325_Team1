"""Safely link verified Banner course-professor associations from an audit CSV."""

import csv
import string
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django_mongodb_backend import transaction

from apps.catalog.models import Course, Professor
from apps.catalog.services import link_course_and_professor

REQUIRED_COLUMNS = ("course_code", "course_title", "professor_name", "term", "supporting_crns")


def normalize(value: str) -> str:
    """Casefold and normalize whitespace and punctuation for exact key matching."""
    value = unicodedata.normalize("NFKC", value or "").casefold()
    return " ".join("".join(" " if char in string.punctuation else char for char in value).split())


class Command(BaseCommand):
    help = "Dry-run or apply verified course-professor links from an audit report."

    def add_arguments(self, parser) -> None:
        default_file = (
            Path(settings.BASE_DIR) / "audit_reports" / "proposed_course_professor_links.csv"
        )
        parser.add_argument(
            "--file", default=str(default_file), help="Proposed-links CSV from the Banner audit."
        )
        parser.add_argument(
            "--apply", action="store_true", help="Write the resolved links. Default is dry-run."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        path = Path(options["file"])
        rows = self._load_and_validate(path)
        resolved, skipped = self._resolve(rows)
        already_present, to_add = [], []
        seen = set()
        for row_number, course, professor, _row in resolved:
            key = (course.pk, professor.pk)
            if key in seen:
                skipped.append(
                    (row_number, "duplicate course-professor proposal; duplicate row ignored")
                )
                continue
            seen.add(key)
            if course.pk in professor.course_ids and professor.pk in course.professor_ids:
                already_present.append((course, professor))
            else:
                to_add.append((course, professor))

        added = 0
        if options["apply"] and to_add:
            try:
                with transaction.atomic():
                    for course, professor in to_add:
                        link_course_and_professor(course, professor)
                        added += 1
            except Exception as exc:
                raise CommandError(f"Apply failed; the transaction was rolled back: {exc}") from exc

        self.stdout.write(f"Already present: {len(already_present)}")
        self.stdout.write(f"Would be added: {len(to_add)}")
        self.stdout.write(f"Added: {added}")
        self.stdout.write(f"Skipped: {len(skipped)}")
        for row_number, reason in skipped:
            self.stdout.write(self.style.WARNING(f"Row {row_number}: skipped — {reason}"))
        if not options["apply"]:
            self.stdout.write(
                "Dry-run only; no relationships were changed. Use --apply to write resolved links."
            )

    def _load_and_validate(self, path: Path) -> list[tuple[int, dict[str, str]]]:
        if not path.is_file():
            raise CommandError(f"Proposed-links CSV not found at {path}")
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as source:
                reader = csv.DictReader(source, strict=True)
                if reader.fieldnames is None:
                    raise CommandError("Proposed-links CSV is empty or has no header row.")
                fields = [field.strip() if field else "" for field in reader.fieldnames]
                if len(fields) != len(set(fields)):
                    raise CommandError("Proposed-links CSV contains duplicate column names.")
                reader.fieldnames = fields
                missing = [field for field in REQUIRED_COLUMNS if field not in fields]
                if missing:
                    raise CommandError(
                        f"Proposed-links CSV is missing required columns: {', '.join(missing)}"
                    )
                rows = []
                for row_number, raw in enumerate(reader, start=2):
                    if None in raw:
                        raise CommandError(f"Row {row_number} has more values than the CSV header.")
                    row = {
                        key: (value or "").strip() for key, value in raw.items() if key is not None
                    }
                    missing_values = [field for field in REQUIRED_COLUMNS if not row.get(field)]
                    if missing_values:
                        raise CommandError(
                            f"Row {row_number} is invalid; blank required values: {', '.join(missing_values)}"
                        )
                    rows.append((row_number, row))
        except csv.Error as exc:
            raise CommandError(f"Proposed-links CSV is malformed: {exc}") from exc
        if not rows:
            raise CommandError("Proposed-links CSV contains no association rows.")
        return rows

    def _resolve(self, rows: list[tuple[int, dict[str, str]]]):
        courses_by_key: dict[tuple[str, str], list[Course]] = defaultdict(list)
        for course in Course.objects.all():
            courses_by_key[(normalize(course.code), normalize(course.title))].append(course)
        professors_by_name: dict[str, list[Professor]] = defaultdict(list)
        for professor in Professor.objects.all():
            full_name = f"{professor.first_name} {professor.last_name}"
            professors_by_name[normalize(full_name)].append(professor)

        resolved, skipped = [], []
        for row_number, row in rows:
            courses = courses_by_key.get(
                (normalize(row["course_code"]), normalize(row["course_title"])), []
            )
            professors = professors_by_name.get(normalize(row["professor_name"]), [])
            reasons = []
            if not courses:
                reasons.append("course code and title did not match an existing course")
            elif len(courses) > 1:
                reasons.append("course code and title matched multiple courses")
            if not professors:
                reasons.append("professor name did not match an existing professor")
            elif len(professors) > 1:
                reasons.append("professor name matched multiple professors")
            if reasons:
                skipped.append((row_number, "; ".join(reasons)))
            else:
                resolved.append((row_number, courses[0], professors[0], row))
        return resolved, skipped
