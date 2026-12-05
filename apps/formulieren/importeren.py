"""Antwoorden eenmalig inlezen uit een Excel-bestand, bv. leden die zich inschreven voor de website bestond.

De eerste rij bevat de kolomnamen:
- een kolom met de naam van een vraag wordt het antwoord op die vraag;
- een kolom met de naam van een afvinkvakje (bv. "Betaald aan VWB") zet dat vakje aan bij ja, x, ok, 1 of v;
- "Ingediend op" (datum) en "Bestelling" zijn optioneel; zonder bestelling staat er "import";
- andere kolommen worden ook bewaard, als extra antwoord met die kolomnaam.

Er gaan geen mails uit. Een rij met dezelfde voor- en familienaam (of anders hetzelfde e-mailadres) als een
bestaand antwoord wordt overgeslagen, zodat je hetzelfde bestand gerust twee keer kan inlezen.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from io import BytesIO

from django.db import transaction
from django.utils import timezone

from .herinschrijving import EMAIL_LABELS, FIRST_NAME_LABELS, LAST_NAME_LABELS, first_answer, normalize
from .models import Question, Submission, normalize_be_phone, normalize_national_number

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 2000
CREATED = "ingediend op"
ORDER = "bestelling"
TRUE_VALUES = {"ja", "j", "x", "ok", "1", "v", "true", "waar", "yes"}


class AnswersImportError(Exception):
    pass


@dataclass
class Result:
    imported: int = 0
    skipped: list = field(default_factory=list)
    extra_columns: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def _text(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _created_at(value):
    if isinstance(value, datetime):
        return timezone.make_aware(value) if timezone.is_naive(value) else value
    text = _text(value)
    for fmt in ("%d/%m/%Y %H:%M", "%d/%m/%Y", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return timezone.make_aware(datetime.strptime(text, fmt))
        except ValueError:
            continue
    return None


def read_rows(raw):
    import openpyxl

    try:
        workbook = openpyxl.load_workbook(BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - elk leesprobleem wordt één duidelijke melding
        raise AnswersImportError("Dit bestand kon niet gelezen worden. Bewaar het als Excel-bestand (.xlsx).") from exc
    rows = [list(row) for row in workbook.worksheets[0].iter_rows(values_only=True)]
    rows = [row for row in rows if any(_text(cell) for cell in row)]
    if len(rows) < 2:
        raise AnswersImportError("Het bestand heeft geen rijen onder de kolomnamen.")
    if len(rows) > MAX_ROWS + 1:
        raise AnswersImportError(f"Te veel rijen: maximaal {MAX_ROWS} per keer.")
    return rows


def person_key(answers, email):
    by_label = {label: str(value) for label, value in answers}
    first = normalize(first_answer(by_label, FIRST_NAME_LABELS))
    last = normalize(first_answer(by_label, LAST_NAME_LABELS))
    if first or last:
        return ("naam", first, last)
    mail = (first_answer(by_label, EMAIL_LABELS) or email or "").lower()
    return ("email", mail) if mail else None


def import_submissions(form, raw):
    rows = read_rows(raw)
    header = [_text(cell) for cell in rows[0]]
    questions = {q.label.strip().casefold(): q for q in form.questions.all()}
    checks = {label.casefold(): label for label in form.check_labels()}
    result = Result()
    seen_columns = set()
    columns = []  # (index, soort, naam)
    for index, name in enumerate(header):
        key = name.casefold()
        if not name or key in seen_columns:
            continue
        seen_columns.add(key)
        if key == CREATED:
            columns.append((index, "created", name))
        elif key == ORDER:
            columns.append((index, "order", name))
        elif key in checks:
            columns.append((index, "check", checks[key]))
        elif key in questions:
            columns.append((index, "question", questions[key]))
        else:
            columns.append((index, "extra", name))
            result.extra_columns.append(name)
    if not any(kind == "question" for _, kind, _ in columns):
        raise AnswersImportError(
            "Geen enkele kolomnaam komt overeen met een vraag van dit formulier. "
            "Zet de vragen letterlijk in de eerste rij, bv. " + ", ".join(q.label for q in form.questions.all()[:4]) + "."
        )

    existing = {person_key(s.answers, s.email) for s in form.submissions.all()}
    existing.discard(None)
    with transaction.atomic():
        for line, row in enumerate(rows[1:], start=2):
            row = row + [None] * (len(header) - len(row))
            answers, row_checks, created_at, order_number, email = [], {}, None, "import", ""
            for index, kind, target in columns:
                value = row[index]
                if kind == "created":
                    created_at = _created_at(value)
                elif kind == "order":
                    order_number = _text(value) or order_number
                elif kind == "check":
                    row_checks[target] = _text(value).casefold() in TRUE_VALUES
                elif kind == "question":
                    text = _text(value)
                    if text and target.kind == Question.NATIONAL_NUMBER:
                        clean = normalize_national_number(text)
                        if clean is None:
                            result.warnings.append(f"rij {line}: rijksregisternummer '{text}' klopt niet (toch bewaard)")
                        text = clean or text
                    elif text and target.kind == Question.PHONE:
                        text = normalize_be_phone(text) or text
                    elif text and target.kind == Question.EMAIL:
                        text = text.lower()
                        email = email or text
                    answers.append([target.label, text])
                else:
                    text = _text(value)
                    if text:
                        answers.append([target, text])
            if not any(value for _, value in answers):
                continue
            key = person_key(answers, email)
            if key is not None and key in existing:
                result.skipped.append(f"rij {line}: staat er al")
                continue
            submission = Submission.objects.create(
                form=form, answers=answers, email=email, order_number=order_number[:20], checks=row_checks
            )
            if created_at:
                Submission.objects.filter(pk=submission.pk).update(created_at=created_at)
            if key is not None:
                existing.add(key)
            result.imported += 1
    return result
