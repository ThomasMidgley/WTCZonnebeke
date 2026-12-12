from io import BytesIO

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone
from openpyxl import load_workbook

from apps.core.antispam import STAMP_FIELD
from apps.core.tests_antispam import old_stamp

from .models import Form, Question, Submission, normalize_be_phone, visible_questions


def make_form(**kwargs):
    form = Form.objects.create(title="Vrijwilligers WaCaCa", notify_emails="secretaris@example.com", **kwargs)
    questions = [
        ("Naam", Question.TEXT, True, "", "", None),
        ("E-mailadres", Question.EMAIL, True, "", "", None),
        ("Gsm", Question.PHONE, True, "", "", None),
        ("Kom je helpen?", Question.CHOICE, True, "Ja\nNee", "Nee", 0),
        ("Welke shift?", Question.CHOICES_MULTI, True, "Voormiddag\nNamiddag", "", None),
    ]
    for position, (label, kind, required, choices, jump_answer, jump_to) in enumerate(questions):
        Question.objects.create(form=form, sort_order=position, label=label, kind=kind, required=required,
                                choices=choices, jump_answer=jump_answer, jump_to=jump_to)
    return form


class HelperTests(TestCase):
    def test_phone(self):
        self.assertEqual(normalize_be_phone("0470 12 34 56"), "+32470123456")
        self.assertEqual(normalize_be_phone("+32 470/12.34.56"), "+32470123456")
        self.assertEqual(normalize_be_phone("0032 51 12 34 56"), "+3251123456")
        self.assertIsNone(normalize_be_phone("12345"))
        self.assertIsNone(normalize_be_phone("+33612345678"))

    def test_jumps(self):
        form = make_form()
        questions = list(form.questions.all())
        self.assertEqual(visible_questions(questions, {3: "Ja"}), [0, 1, 2, 3, 4])
        self.assertEqual(visible_questions(questions, {3: "Nee"}), [0, 1, 2, 3])


@override_settings(TURNSTILE_SECRET_KEY="", TURNSTILE_SITE_KEY="")
class PublicFormTests(TestCase):
    def setUp(self):
        self.form = make_form(one_per_email=True)
        self.url = self.form.get_absolute_url()

    def post(self, **extra):
        data = {STAMP_FIELD: old_stamp(), "q_0": "An Peeters", "q_1": "An@Example.com", "q_2": "0470 12 34 56", "q_3": "Ja", "q_4": ["Namiddag"]}
        data.update(extra)
        return self.client.post(self.url, data)

    def test_render_noindex(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Kom je helpen?")
        self.assertContains(response, 'data-jump-to="0"')
        self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow")

    def test_submit_and_mails(self):
        from apps.core.models import Clubgegevens

        club = Clubgegevens.load()
        club.email = "info@example.com"
        club.save()
        response = self.post()
        self.assertRedirects(response, f"{self.url}bedankt/")
        submission = Submission.objects.get()
        self.assertEqual(submission.email, "an@example.com")
        self.assertIn(["Gsm", "+32470123456"], submission.answers)
        self.assertIn(["Welke shift?", "Namiddag"], submission.answers)
        self.assertEqual([m.to for m in mail.outbox], [["an@example.com"], ["secretaris@example.com"]])
        self.assertEqual(mail.outbox[0].cc, ["info@example.com"])  # bevestiging in kopie naar de club

    def test_jump_skips_required_question(self):
        response = self.post(q_3="Nee", q_4=[])
        self.assertEqual(response.status_code, 302)
        labels = [label for label, _ in Submission.objects.get().answers]
        self.assertNotIn("Welke shift?", labels)

    def test_validation(self):
        response = self.post(q_2="123")
        self.assertContains(response, "geldig Belgisch nummer")
        response = self.post(q_4=[])
        self.assertContains(response, "verplicht veld")
        self.assertFalse(Submission.objects.exists())

    def test_one_per_email(self):
        self.post()
        response = self.post()
        self.assertContains(response, "al ingevuld")
        self.assertEqual(Submission.objects.count(), 1)

    def test_honeypot(self):
        response = self.post(website_url="http://spam")
        self.assertRedirects(response, f"{self.url}bedankt/")  # stil: de bot merkt niets
        self.assertFalse(Submission.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_too_fast_or_without_stamp(self):
        from apps.core.antispam import make_stamp

        self.assertContains(self.post(**{STAMP_FIELD: make_stamp()}), "erg snel")
        self.assertContains(self.post(**{STAMP_FIELD: "vals"}), "liep iets mis")
        self.assertFalse(Submission.objects.exists())

    def test_closed(self):
        self.form.closes_at = timezone.now()
        self.form.save()
        self.assertContains(self.client.get(self.url), "afgesloten")
        self.post()
        self.assertFalse(Submission.objects.exists())

    def test_turnstile_required_when_configured(self):
        with override_settings(TURNSTILE_SECRET_KEY="geheim", TURNSTILE_SITE_KEY="sitekey"):
            response = self.client.get(self.url)
            self.assertIn("challenges.cloudflare.com", response["Content-Security-Policy"])
            response = self.post()
            self.assertContains(response, "geen robot")

    def test_admin_answers_and_export(self):
        self.post()
        admin = get_user_model().objects.create_superuser("beheer", "beheer@example.com", "x" * 14)
        self.client.force_login(admin)
        self.assertContains(self.client.get(f"/admin/formulieren/{self.form.pk}/antwoorden/"), "An Peeters")
        response = self.client.get(f"/admin/formulieren/{self.form.pk}/export/")
        sheet = load_workbook(BytesIO(response.content)).active
        self.assertEqual(sheet["D1"].value, "Naam")
        self.assertEqual(sheet["D2"].value, "An Peeters")
        self.assertContains(self.client.get("/admin/formulieren/"), "1 antwoord")

    def test_admin_clear_answers(self):
        self.post()
        admin = get_user_model().objects.create_superuser("beheer", "beheer@example.com", "x" * 14)
        self.client.force_login(admin)
        url = f"/admin/formulieren/{self.form.pk}/wissen/"
        self.assertContains(self.client.get(f"/admin/formulieren/{self.form.pk}/antwoorden/"), url)
        self.assertContains(self.client.get(url), "alle 1 antwoord")
        self.assertTrue(Submission.objects.exists())  # bekijken wist niets
        self.client.post(url)
        self.assertFalse(Submission.objects.exists())
        self.form.refresh_from_db()  # het formulier zelf blijft
        self.post()  # en kan opnieuw ingevuld worden, ook met hetzelfde adres
        self.assertEqual(Submission.objects.count(), 1)

    def test_admin_only_for_superusers(self):
        user = get_user_model().objects.create_user("lid", "lid@example.com", is_staff=True)
        self.client.force_login(user)
        self.assertNotEqual(self.client.get(f"/admin/formulieren/{self.form.pk}/export/").status_code, 200)
        self.post()
        self.client.post(f"/admin/formulieren/{self.form.pk}/wissen/")
        self.assertTrue(Submission.objects.exists())


class NationalNumberTests(TestCase):
    def test_check_digits(self):
        from .models import normalize_national_number

        self.assertEqual(normalize_national_number("85073003328"), "85.07.30-033.28")
        self.assertEqual(normalize_national_number("85.07.30-033.28"), "85.07.30-033.28")
        self.assertEqual(normalize_national_number("12031212313"), "12.03.12-123.13")  # geboren na 2000
        self.assertIsNone(normalize_national_number("85073003329"))
        self.assertIsNone(normalize_national_number("8507300332"))


class MembershipCompareTests(TestCase):
    def setUp(self):
        import uuid

        from apps.cyql.models import Member
        from apps.shop.models import Product

        self.form = Form.objects.create(title="Lidgeld")
        Product.objects.create(slug="lidgeld", title="1e aansluiting", kind=Product.KIND_MEMBERSHIP, price=65,
                               form=self.form)
        for first, last, email in [("An", "Peeters", "an@example.com"), ("Jef", "Vandamme", "jef@example.com")]:
            Submission.objects.create(form=self.form, email=email,
                                      answers=[["Naam", last], ["Voornaam", first], ["E-mailadres", email]])
        # Zelfde persoon twee keer ingeschreven telt één keer.
        Submission.objects.create(form=self.form, email="jef@example.com",
                                  answers=[["Naam", "Vandamme"], ["Voornaam", "Jef"], ["E-mailadres", "jef@example.com"]])
        for first, last, email in [("Ann", "Peeters", "an@example.com"), ("Piet", "Desmet", "piet@example.com")]:
            Member.objects.create(cyql_id=uuid.uuid4(), first_name=first, last_name=last, email=email, status="APPROVED")
        admin = get_user_model().objects.create_superuser("beheer", "beheer@example.com", "x" * 14)
        self.client.force_login(admin)

    def test_three_scenarios(self):
        from apps.formulieren.herinschrijving import compare

        both, only_list, only_cyql = compare(self.form)
        self.assertEqual([p.full_name for p, _ in both], ["An Peeters"])  # gevonden via e-mailadres
        self.assertEqual([p.full_name for p in only_list], ["Jef Vandamme"])
        self.assertEqual([m.full_name for m in only_cyql], ["Piet Desmet"])

    def test_page_and_exports(self):
        self.assertContains(self.client.get(f"/admin/formulieren/{self.form.pk}/antwoorden/"), "Vergelijken met Cyql")
        page = self.client.get(f"/admin/formulieren/{self.form.pk}/cyql/")
        self.assertContains(page, "Jef Vandamme")
        self.assertContains(page, "Piet Desmet")
        csv_response = self.client.get(f"/admin/formulieren/{self.form.pk}/cyql/import-cyql.csv")
        self.assertEqual(csv_response.content.decode().splitlines(), ["email;firstname;lastname", "jef@example.com;Jef;Vandamme"])
        xlsx = self.client.get(f"/admin/formulieren/{self.form.pk}/cyql/inactieve-leden.xlsx")
        sheet = load_workbook(BytesIO(xlsx.content)).active
        self.assertEqual([c.value for c in sheet[2]], ["Piet", "Desmet", "piet@example.com"])

    def test_membership_answers_have_fixed_columns(self):
        from decimal import Decimal

        from apps.shop.models import Order, OrderLine, Product

        self.form.admin_checks = "Betaald aan VWB"
        self.form.save()
        product = Product.objects.get(slug="lidgeld")
        order = Order.objects.create(name="Jef Vandamme", email="jef@example.com", total=Decimal("75"))
        OrderLine.objects.create(order=order, product=product, title="1e aansluiting", quantity=1, unit_price=Decimal("75"))
        Submission.objects.create(form=self.form, email="jef@example.com", order_number=order.number, answers=[
            ["Aansluiting", "1e aansluiting"], ["Besteld door", "Jef Vandamme"], ["Naam", "Vandamme"],
            ["Voornaam", "Mia"], ["E-mailadres", "mia@example.com"], ["Telefoon", "0470 12 34 56"]])
        Submission.objects.create(form=self.form, email="", order_number="ledenlijst 2027", answers=[
            ["Aansluiting", "2e aansluiting"], ["Naam", "Maes"], ["Voornaam", "Lies"], ["Bedrag (ledenlijst)", 60]])
        page = self.client.get(f"/admin/formulieren/{self.form.pk}/antwoorden/")
        self.assertEqual(page.context["header"], [
            "Ingediend op", "E-mailadres", "Rijksregisternummer", "Naam", "Voornaam", "Straat en nummer", "Postcode",
            "Gemeente", "Geboortedatum", "Geslacht", "Telefoon", "Aansluiting", "Bedrag"])
        self.assertEqual(page.context["checks"], ["Betaald aan VWB"])
        rows = [row["cells"] for row in page.context["table"]]
        self.assertEqual(rows[-2][1:], ["mia@example.com", "", "Vandamme", "Mia", "", "", "", "", "", "0470 12 34 56",
                                        "1e aansluiting", "€ 75,00"])
        self.assertEqual(rows[-1][11:], ["2e aansluiting", "€ 60,00"])
        self.assertNotContains(page, "Besteld door")
        sheet = load_workbook(BytesIO(self.client.get(f"/admin/formulieren/{self.form.pk}/export/").content)).active
        self.assertEqual([c.value for c in sheet[1]][:3], ["Betaald aan VWB", "Ingediend op", "E-mailadres"])

    def test_free_family_members_are_not_compared(self):
        from apps.formulieren.herinschrijving import compare

        Submission.objects.create(form=self.form, email="jef@example.com", answers=[
            ["Aansluiting", "Gratis gezinsaansluiting"], ["Naam", "Vandamme"], ["Voornaam", "Mia"],
            ["E-mailadres", "jef@example.com"]])
        Submission.objects.create(form=self.form, email="lies@example.com", answers=[
            ["Aansluiting", "2e aansluiting"], ["Naam", "Maes"], ["Voornaam", "Lies"], ["E-mailadres", "lies@example.com"]])
        _, only_list, _ = compare(self.form)
        self.assertEqual([p.full_name for p in only_list], ["Jef Vandamme", "Lies Maes"])
        csv_text = self.client.get(f"/admin/formulieren/{self.form.pk}/cyql/import-cyql.csv").content.decode()
        self.assertNotIn("Mia", csv_text)
        page = self.client.get(f"/admin/formulieren/{self.form.pk}/cyql/")
        self.assertContains(page, "Gratis gezinsleden in de lijst (1)")

    def test_other_forms_have_no_compare_button(self):
        other = make_form()
        self.assertNotContains(self.client.get(f"/admin/formulieren/{other.pk}/antwoorden/"), "Vergelijken met Cyql")


class ImportAnswersTests(TestCase):
    def setUp(self):
        self.form = Form.objects.create(title="Lidgeld", admin_checks="Betaald aan VWB")
        for position, (label, kind) in enumerate([
            ("Rijksregisternummer", Question.NATIONAL_NUMBER), ("Naam", Question.TEXT), ("Voornaam", Question.TEXT),
            ("Geboortedatum", Question.DATE), ("Telefoon", Question.PHONE), ("E-mailadres", Question.EMAIL),
        ]):
            Question.objects.create(form=self.form, sort_order=position, label=label, kind=kind)
        Submission.objects.create(form=self.form, email="an@example.com",
                                  answers=[["Naam", "Peeters"], ["Voornaam", "An"], ["E-mailadres", "an@example.com"]])
        admin = get_user_model().objects.create_superuser("beheer", "beheer@example.com", "x" * 14)
        self.client.force_login(admin)

    def xlsx(self, rows):
        from openpyxl import Workbook

        workbook = Workbook()
        for row in rows:
            workbook.active.append(row)
        workbook.active.append([None] * len(rows[0]))  # lege rij telt niet
        buffer = BytesIO()
        workbook.save(buffer)
        buffer.seek(0)
        buffer.name = "leden.xlsx"
        return buffer

    def test_import(self):
        from datetime import datetime

        upload = self.xlsx([
            ["Aansluiting", "Naam", "Voornaam", "Rijksregisternummer", "Geboortedatum", "Telefoon", "E-mailadres",
             "Betaald aan VWB", "Ingediend op"],
            ["1e aansluiting", "Vandamme", "Jef", "85073003328", datetime(1985, 7, 30), "0470 12 34 56",
             "Jef@Example.com", "ja", "15/10/2026"],
            ["1e aansluiting", "Peeters", "An", "", None, "", "an@example.com", "", None],  # staat er al
            ["Gratis gezinsaansluiting", "Vandamme", "Lien", "123", None, "", "", "", None],
        ])
        page = self.client.get(f"/admin/formulieren/{self.form.pk}/importeren/")
        self.assertContains(page, "Rijksregisternummer")
        response = self.client.post(f"/admin/formulieren/{self.form.pk}/importeren/", {"file": upload}, follow=True)
        self.assertContains(response, "2 antwoorden ingelezen. 1 overgeslagen")
        self.assertContains(response, "rijksregisternummer")
        self.assertEqual(len(mail.outbox), 0)
        jef = Submission.objects.get(email="jef@example.com")
        answers = dict(jef.answers)
        self.assertEqual(answers["Rijksregisternummer"], "85.07.30-033.28")
        self.assertEqual(answers["Geboortedatum"], "30/07/1985")
        self.assertEqual(answers["Telefoon"], "+32470123456")
        self.assertEqual(answers["Aansluiting"], "1e aansluiting")
        self.assertEqual(jef.checks, {"Betaald aan VWB": True})
        self.assertEqual((jef.order_number, timezone.localtime(jef.created_at).date().isoformat()), ("import", "2026-10-15"))
        self.assertEqual(Submission.objects.filter(form=self.form).count(), 3)
        # Hetzelfde bestand nog eens: niets nieuws.
        upload.seek(0)
        self.client.post(f"/admin/formulieren/{self.form.pk}/importeren/", {"file": upload})
        self.assertEqual(Submission.objects.filter(form=self.form).count(), 3)

    def test_wrong_columns_and_template(self):
        upload = self.xlsx([["Lid", "Adres"], ["Jef Vandamme", "Straat 1"]])
        response = self.client.post(f"/admin/formulieren/{self.form.pk}/importeren/", {"file": upload})
        self.assertContains(response, "Niets ingelezen")
        template = self.client.get(f"/admin/formulieren/{self.form.pk}/sjabloon.xlsx")
        sheet = load_workbook(BytesIO(template.content)).active
        self.assertEqual([c.value for c in sheet[1]][-2:], ["E-mailadres", "Betaald aan VWB"])
