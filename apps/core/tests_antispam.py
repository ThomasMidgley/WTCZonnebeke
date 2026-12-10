import time
from unittest import mock

from django.core import signing
from django.test import SimpleTestCase, override_settings

from apps.core import antispam


def old_stamp(seconds=60):
    """Tijdstip alsof het formulier al even openstond, voor tests die gewoon willen versturen."""
    return signing.dumps({"t": time.time() - seconds}, salt=antispam.SALT)


@override_settings(TURNSTILE_SITE_KEY="", TURNSTILE_SECRET_KEY="")
class AntispamTests(SimpleTestCase):
    def test_timing(self):
        self.assertIsNone(antispam.timing_error(old_stamp()))
        self.assertEqual(antispam.timing_error(antispam.make_stamp()), antispam.TOO_FAST)
        self.assertEqual(antispam.timing_error(""), antispam.NO_STAMP)
        self.assertEqual(antispam.timing_error(None), antispam.NO_STAMP)
        self.assertEqual(antispam.timing_error(old_stamp()[:-2] + "xx"), antispam.NO_STAMP)
        stamp = old_stamp()
        with mock.patch("django.core.signing.time.time", return_value=time.time() + antispam.MAX_AGE + 10):
            self.assertEqual(antispam.timing_error(stamp), antispam.EXPIRED)

    def test_honeypot(self):
        self.assertTrue(antispam.is_honeypot({"website_url": "http://spam"}))
        self.assertFalse(antispam.is_honeypot({"website_url": "  "}))
        self.assertFalse(antispam.is_honeypot({}))

    def test_turnstile_only_with_both_keys(self):
        self.assertFalse(antispam.turnstile_enabled())
        with override_settings(TURNSTILE_SITE_KEY="sitekey"):
            self.assertFalse(antispam.turnstile_enabled())
        with override_settings(TURNSTILE_SITE_KEY="sitekey", TURNSTILE_SECRET_KEY="geheim"):
            self.assertTrue(antispam.turnstile_enabled())
            self.assertEqual(antispam.check({antispam.STAMP_FIELD: old_stamp()}), antispam.NO_TURNSTILE)
            with mock.patch("apps.core.antispam.requests.post") as post:
                post.return_value.json.return_value = {"success": True}
                self.assertIsNone(antispam.check({antispam.STAMP_FIELD: old_stamp(), "cf-turnstile-response": "tok"}, "1.2.3.4"))
                self.assertEqual(post.call_args.kwargs["data"]["remoteip"], "1.2.3.4")
