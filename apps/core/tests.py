from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.accounts.roles import STOCK_GROUP
from apps.core import colors
from apps.core.antispam import STAMP_FIELD
from apps.core.models import Huisstijl, Integraties, QrInfo, Toegang
from apps.core.tests_antispam import old_stamp

TENANT = "00000000-0000-0000-0000-000000000001"


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class SiteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_site", verbosity=0)

    def test_all_pages_render(self):
        for url in [
            "/", "/lid-worden/", "/evenementen/", "/evenementen/wacaca/", "/evenementen/nonnebossentocht/",
            "/kalender/", "/klassement/", "/bestuur/", "/clubreglement/", "/cyql/", "/contact/", "/downloads/",
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_seed_keeps_admin_changes_on_existing_site(self):
        # Bij elke start van de container draait seed_site: wat beheerders wijzigden, mag niet terugkomen.
        from wagtail.contrib.redirects.models import Redirect

        from apps.core.models import Sponsor
        from apps.pages.models import CalendarPage, HomePage

        home = HomePage.objects.get()
        home.hero_button_page = None
        home.save_revision().publish()
        Sponsor.objects.filter(name="Deneut Sanitair").delete()
        CalendarPage.objects.get().delete()
        Redirect.objects.filter(old_path="/pagina/170").delete()

        call_command("seed_site", verbosity=0)

        self.assertIsNone(HomePage.objects.get().hero_button_page)
        self.assertFalse(Sponsor.objects.filter(name="Deneut Sanitair").exists())
        self.assertFalse(CalendarPage.objects.exists())
        self.assertTrue(Redirect.objects.filter(old_path="/pagina/170").exists())  # QR- en oude links blijven werken

        call_command("seed_site", "--alles", verbosity=0)
        self.assertTrue(Sponsor.objects.filter(name="Deneut Sanitair").exists())
        self.assertTrue(CalendarPage.objects.exists())

    def test_photo_block_renders(self):
        # Een foto in de inhoud van een pagina gaf een fout 500 (ongeldige image-tag).
        from wagtail.images import get_image_model

        from apps.pages.models import CyqlPage

        image = get_image_model().objects.first()
        page = CyqlPage.objects.get()
        page.body = list(page.body.raw_data) + [{"type": "image", "value": {"image": image.pk, "caption": "Op de fiets"}}]
        page.save_revision().publish()
        response = self.client.get("/cyql/")
        self.assertContains(response, "<figcaption>Op de fiets</figcaption>")
        self.assertContains(response, 'loading="lazy"')

    def test_cyql_widget_loads_after_click(self):
        from django.core.exceptions import ValidationError

        from .models import CyqlApp, parse_cyql_widget

        code = (
            "<script> (function(d,e,i,l,h,v,cr,m){ var f=d.getElementsByTagName('script')[0];"
            "var j=d.createElement('script'); j.async=true;j.src= 'https://dashboard.cyql.app/widgets/cw.js?e='+e+"
            "'&i='+i+'&l='+l+'&h='+h+'&v='+v+'&cr='+cr+'&m='+m; f.parentNode.insertBefore(j,f); })"
            "(document, 'cyql-widget-rides', 'abc-123', 'nl', '506px', 'rides', 'false', 'metric'); </script> "
            '<div id="cyql-widget-rides"></div>'
        )
        self.assertEqual(parse_cyql_widget(code)["i"], "abc-123")
        for wrong in ["<script>alert(1)</script>", code.replace("'nl'", "'nl\\'+alert(1)+\\''")]:
            with self.assertRaises(ValidationError):
                parse_cyql_widget(wrong)

        response = self.client.get("/cyql/")
        self.assertNotContains(response, "data-cyql-widget")
        self.assertNotIn("cyql.app", response["Content-Security-Policy"])
        settings = CyqlApp.load()
        settings.widget_code = code
        settings.full_clean()
        settings.save()
        response = self.client.get("/cyql/")
        self.assertContains(response, '<div id="cyql-widget-rides"></div>', html=True)
        self.assertContains(
            response,
            'data-cyql-widget="https://dashboard.cyql.app/widgets/cw.js?e=cyql-widget-rides&amp;i=abc-123&amp;l=nl'
            '&amp;h=506px&amp;v=rides&amp;cr=false&amp;m=metric"',
        )
        self.assertNotContains(response, "<script> (function")
        self.assertIn("script-src 'self' https://*.cyql.app", response["Content-Security-Policy"])
        self.assertNotIn("cyql.app", self.client.get("/")["Content-Security-Policy"])

    def test_empty_photo_block_in_preview(self):
        # Een nieuw fotoblok zonder gekozen foto gaf een fout 500 in het voorbeeld van de beheeromgeving.
        from django.template.loader import render_to_string

        from apps.pages.blocks import ImageBlock

        block = ImageBlock()
        html = render_to_string("blocks/image.html", {"value": block.to_python({"image": None, "caption": ""})})
        self.assertNotIn("<figure>", html)

    def test_home_shows_main_sponsors_and_footer(self):
        html = self.client.get("/").content.decode()
        for name in ["Fietstechniek Gheysen", "De Oude Timmerie", "Garage Ghesquiere", "Deneut Sanitair"]:
            self.assertIn(name, html)
        self.assertIn('href="https://www.postmill.be"', html)
        self.assertIn("© WTC Zonnebeke vzw", html)

    def test_footer_links_to_chosen_documents(self):
        from django.core.files.base import ContentFile
        from wagtail.documents import get_document_model

        from apps.core.models import Links

        html = self.client.get("/").content.decode()
        self.assertNotIn("Privacyverklaring</a>", html)
        Document = get_document_model()
        links = Links.load()
        links.statuten = Document.objects.create(title="Statuten", file=ContentFile(b"pdf", name="statuten.pdf"))
        links.privacy = Document.objects.create(title="Privacy", file=ContentFile(b"pdf", name="privacy.pdf"))
        links.save()
        html = self.client.get("/").content.decode()
        self.assertIn(f'href="{links.statuten.url}">Statuten</a>', html)
        self.assertIn(f'href="{links.privacy.url}">Privacyverklaring</a>', html)

    def test_social_logos_on_home(self):
        html = self.client.get("/").content.decode()
        social = html[html.index('class="social"'):]
        self.assertIn('href="https://www.facebook.com/zonnebeke/"', social)
        self.assertIn('href="https://www.strava.com/clubs/107957/"', social)
        self.assertIn("<svg", social)

    def test_qr_page_keeps_old_address(self):
        response = self.client.get("/index.php?id=900")
        html = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn("EVENEMENTEN QR INFO", html)
        self.assertIn("0478 27 67 85", html)
        self.assertIn("Zaterdag 11 april 2026", html)
        self.assertNotIn("site-header", html)

    def test_qr_page_date_follows_settings(self):
        info = QrInfo.load()
        info.event_date = "2027-04-10"
        info.save()
        self.assertIn("Zaterdag 10 april 2027", self.client.get("/index.php?id=900").content.decode())

    def test_legacy_urls_redirect(self):
        self.assertRedirects(self.client.get("/pagina/170"), "/bestuur/", status_code=301)
        self.assertRedirects(
            self.client.get("/%5Cpagina/160"), "/pagina/160", status_code=301, fetch_redirect_response=False
        )
        self.assertRedirects(self.client.get("/index.php"), "/", status_code=301)
        self.assertEqual(self.client.get("/index.php?id=12").status_code, 404)

    def test_robots_blocks_test_environment(self):
        self.assertIn("Disallow: /", self.client.get("/robots.txt").content.decode())

    def test_no_third_party_requests_on_event_page(self):
        html = self.client.get("/evenementen/nonnebossentocht/").content.decode()
        self.assertIn('data-youtube="rI-Dcwxhtbo"', html)
        self.assertNotIn("<iframe", html)

    def test_contact_form_sends_mail_with_reply_to(self):
        response = self.client.post(
            "/contact/",
            {STAMP_FIELD: old_stamp(), "naam": "Jan", "e_mailadres": "jan@example.com", "gsm_nummer": "", "bericht": "Mag ik meerijden?"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[0].reply_to, ["jan@example.com"])
        self.assertIn("Mag ik meerijden?", mail.outbox[0].body)
        # De invuller krijgt een kopie van het eigen bericht, zonder kopie naar de club.
        copy = mail.outbox[1]
        self.assertEqual(copy.to, ["jan@example.com"])
        self.assertEqual(copy.cc, [])
        self.assertIn("Mag ik meerijden?", copy.body)

    def test_contact_confirmation_can_be_switched_off(self):
        from apps.mails.models import MailTemplate

        template = MailTemplate.get("contact_confirmation")
        template.enabled = False
        template.save()
        self.client.post(
            "/contact/",
            {STAMP_FIELD: old_stamp(), "naam": "Jan", "e_mailadres": "jan@example.com", "gsm_nummer": "", "bericht": "Hallo"},
        )
        self.assertEqual(len(mail.outbox), 1)

    def test_contact_messages_not_stored(self):
        from wagtail.contrib.forms.models import FormSubmission

        self.client.post(
            "/contact/",
            {STAMP_FIELD: old_stamp(), "naam": "Jan", "e_mailadres": "jan@example.com", "gsm_nummer": "", "bericht": "Mag ik meerijden?"},
        )
        self.assertEqual(len(mail.outbox), 2)
        self.assertFalse(FormSubmission.objects.exists())

    def test_contact_mail_failure_is_shown(self):
        with mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("smtp weg")):
            response = self.client.post(
                "/contact/",
                {STAMP_FIELD: old_stamp(), "naam": "Jan", "e_mailadres": "jan@example.com", "gsm_nummer": "", "bericht": "Hallo"},
            )
        self.assertContains(response, "kon niet verstuurd worden")

    def test_admin_has_one_forms_menu(self):
        admin = get_user_model().objects.create_superuser("beheer", "beheer@example.com", "x" * 14)
        self.client.force_login(admin)
        html = self.client.get("/admin/").content.decode()
        self.assertEqual(html.count('"name": "formulieren"'), 1)
        self.assertNotIn('"name": "forms"', html)

    def test_downloads_page_before_shop_and_lists_chosen_documents(self):
        from django.core.files.base import ContentFile
        from wagtail.documents import get_document_model

        from apps.pages.models import DownloadItem, DownloadsPage

        html = self.client.get("/").content.decode()
        menu = html[html.index('class="nav-desktop"'):]
        self.assertLess(menu.index('href="/downloads/"'), menu.index('href="/shop/"'))
        Document = get_document_model()
        shown = Document.objects.create(title="Ongevalsaangifte", file=ContentFile(b"%PDF-1.4", name="ongeval.pdf"))
        Document.objects.create(title="Intern verslag", file=ContentFile(b"%PDF-1.4", name="intern.pdf"))
        page = DownloadsPage.objects.get()
        page.downloads.add(DownloadItem(document=shown, description="Binnen 8 dagen bezorgen."))
        page.save_revision().publish()
        html = self.client.get("/downloads/").content.decode()
        self.assertIn("Ongevalsaangifte", html)
        self.assertIn("Binnen 8 dagen bezorgen.", html)
        self.assertIn(shown.url, html)
        self.assertNotIn("Intern verslag", html)

    def test_contact_honeypot_drops_spam(self):
        self.client.post(
            "/contact/",
            {"naam": "Bot", "e_mailadres": "bot@example.com", "bericht": "spam", "website_url": "http://spam"},
        )
        self.assertEqual(len(mail.outbox), 0)

    def test_contact_too_fast_is_refused(self):
        from apps.core.antispam import make_stamp

        data = {"naam": "Bot", "e_mailadres": "bot@example.com", "gsm_nummer": "", "bericht": "spam"}
        self.assertContains(self.client.post("/contact/", {**data, STAMP_FIELD: make_stamp()}), "erg snel")
        self.assertContains(self.client.post("/contact/", data), "liep iets mis")
        self.assertEqual(len(mail.outbox), 0)

    def test_contact_turnstile_when_configured(self):
        data = {STAMP_FIELD: old_stamp(), "naam": "Jan", "e_mailadres": "jan@example.com", "gsm_nummer": "", "bericht": "Hoi"}
        with override_settings(TURNSTILE_SITE_KEY="sitekey", TURNSTILE_SECRET_KEY="geheim"):
            response = self.client.get("/contact/")
            self.assertContains(response, 'data-sitekey="sitekey"')
            self.assertIn("challenges.cloudflare.com", response["Content-Security-Policy"])
            self.assertContains(self.client.post("/contact/", data), "geen robot")
            self.assertEqual(len(mail.outbox), 0)
            with mock.patch("apps.core.antispam.turnstile_ok", return_value=True):
                self.client.post("/contact/", {**data, "cf-turnstile-response": "token"})
            self.assertEqual(len(mail.outbox), 2)

    def test_contact_without_turnstile_keys_has_no_external_script(self):
        response = self.client.get("/contact/")
        self.assertNotContains(response, "challenges.cloudflare.com")
        self.assertNotIn("challenges.cloudflare.com", response["Content-Security-Policy"])

    def test_theme_colors_are_injected(self):
        huisstijl = Huisstijl.load()
        huisstijl.primary_color = "#003366"
        huisstijl.save()
        self.assertIn("--primary:#003366", self.client.get("/").content.decode())

    def test_uploaded_logo_on_site_and_stock_app(self):
        from django.core.files.base import ContentFile

        huisstijl = Huisstijl.load()
        huisstijl.logo.save("nieuw-logo.png", ContentFile(b"png"), save=True)
        self.assertIn(huisstijl.logo.url, self.client.get("/").content.decode())
        manager = get_user_model().objects.create_user("stock", "stock@example.com")
        manager.groups.add(Group.objects.get_or_create(name=STOCK_GROUP)[0])
        self.client.force_login(manager)
        html = self.client.get("/stock/").content.decode()
        self.assertIn(f'class="logo" src="{huisstijl.logo.url}"', html)

    @override_settings(ALLOWED_HOSTS=["www.wtczonnebeke.be"])
    def test_health_works_on_internal_address(self):
        response = self.client.get("/gezond/", HTTP_HOST="127.0.0.1:8000")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/", HTTP_HOST="127.0.0.1:8000").status_code, 400)

    @override_settings(
        ALLOWED_HOSTS=["www.wtc-zonnebeke.be", "wtc-zonnebeke.be", "www.wtczonnebeke.be"],
        CANONICAL_HOST="www.wtc-zonnebeke.be",
    )
    def test_other_domains_redirect_to_canonical_host(self):
        response = self.client.get("/index.php?id=900", HTTP_HOST="www.wtczonnebeke.be")
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], "https://www.wtc-zonnebeke.be/index.php?id=900")
        response = self.client.get("/webshop/", HTTP_HOST="wtc-zonnebeke.be")
        self.assertEqual(response["Location"], "https://www.wtc-zonnebeke.be/webshop/")
        self.assertEqual(self.client.get("/", HTTP_HOST="www.wtc-zonnebeke.be").status_code, 200)
        # Stripe post naar de webhook: nooit doorsturen. Een onbekend domein blijft geweigerd.
        response = self.client.post("/stripe/webhook/", b"{}", content_type="application/json", HTTP_HOST="www.wtczonnebeke.be")
        self.assertNotEqual(response.status_code, 301)
        self.assertEqual(self.client.get("/", HTTP_HOST="evil.example").status_code, 400)

    def test_admin_requires_login(self):
        response = self.client.get("/admin/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])


class ColorTests(TestCase):
    def test_contrast(self):
        self.assertAlmostEqual(colors.contrast("#FFFFFF", "#000000"), 21, places=0)
        self.assertGreater(colors.contrast(colors.darken_until("#FF5200"), "#FFFFFF"), 4.5)

    def test_light_primary_gets_black_text(self):
        # Een lichte basiskleur wordt niet meer geweigerd: de tekst erop wordt zwart.
        light = Huisstijl(primary_color="#3BA9E0", accent_color="#FF5200")
        light.clean()
        self.assertEqual(light.css_variables["--on-primary"], "#1A1A1A")
        self.assertTrue(light.logo_url.endswith("img/logo.svg"))
        self.assertGreaterEqual(colors.contrast(light.css_variables["--primary-text"], "#FFFFFF"), 4.5)
        dark = Huisstijl(primary_color="#231F20", accent_color="#FF5200")
        self.assertEqual(dark.css_variables["--on-primary"], "#FFFFFF")
        self.assertTrue(dark.logo_url.endswith("img/logo-light.svg"))

    def test_svg_logo_with_script_is_refused(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from apps.core.models import validate_logo

        with self.assertRaises(ValidationError):
            validate_logo(SimpleUploadedFile("logo.svg", b'<svg onload="alert(1)"></svg>'))
        with self.assertRaises(ValidationError):
            validate_logo(SimpleUploadedFile("logo.svg", b"<svg><script>alert(1)</script></svg>"))
        validate_logo(SimpleUploadedFile("logo.svg", b'<svg viewBox="0 0 10 10"><path d="M0 0"/></svg>'))


def fake_msal(claims):
    app = mock.Mock()
    app.initiate_auth_code_flow.return_value = {"auth_uri": "https://login.microsoftonline.com/x", "state": "s"}
    app.acquire_token_by_auth_code_flow.return_value = {"id_token_claims": claims}
    return mock.patch("apps.accounts.views.msal.ConfidentialClientApplication", return_value=app)


@override_settings(AZURE_CLIENT_SECRET="test-secret", BOOTSTRAP_ADMIN_EMAILS=[])
class SsoTests(TestCase):
    def setUp(self):
        integraties = Integraties.load()
        integraties.azure_tenant_id = TENANT
        integraties.azure_client_id = "client-id"
        integraties.save()
        toegang = Toegang.load()
        toegang.admin_emails = "beheer@example.be"
        toegang.stock_emails = "Stock@example.be"
        toegang.save()

    def sign_in(self, email, tenant=TENANT):
        claims = {"tid": tenant, "preferred_username": email, "given_name": "Test", "family_name": "Lid"}
        with fake_msal(claims):
            start = self.client.get("/admin/login/?start=1&next=/admin/pages/")
            self.assertEqual(start.status_code, 302)
            return self.client.get("/admin/login/callback/?code=abc&state=s")

    def test_admin_gets_full_access(self):
        response = self.sign_in("beheer@example.be")
        self.assertRedirects(response, "/admin/pages/", fetch_redirect_response=False)
        user = get_user_model().objects.get(username="beheer@example.be")
        self.assertTrue(user.is_superuser)

    def test_stock_manager_gets_limited_access(self):
        self.sign_in("stock@example.be")
        user = get_user_model().objects.get(username="stock@example.be")
        self.assertFalse(user.is_superuser)
        self.assertTrue(user.groups.filter(name=STOCK_GROUP).exists())
        self.assertTrue(user.has_perm("wagtailadmin.access_admin"))

    def test_unknown_user_is_denied(self):
        response = self.sign_in("iemand@example.be")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(get_user_model().objects.filter(username="iemand@example.be").exists())

    def test_other_tenant_is_denied(self):
        response = self.sign_in("beheer@example.be", tenant="other")
        self.assertEqual(response.status_code, 403)

    def test_removed_admin_loses_access(self):
        self.sign_in("beheer@example.be")
        self.client.logout()
        toegang = Toegang.load()
        toegang.admin_emails = ""
        toegang.save()
        self.assertEqual(self.sign_in("beheer@example.be").status_code, 403)
        self.assertFalse(get_user_model().objects.get(username="beheer@example.be").is_staff)

    def test_open_redirect_is_blocked(self):
        claims = {"tid": TENANT, "preferred_username": "beheer@example.be"}
        with fake_msal(claims):
            self.client.get("/admin/login/?start=1&next=https://evil.example/")
            response = self.client.get("/admin/login/callback/?code=abc&state=s")
        self.assertRedirects(response, "/admin/", fetch_redirect_response=False)
