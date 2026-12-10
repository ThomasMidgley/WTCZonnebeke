"""Bescherming van de publieke formulieren tegen spambots.

Drie lagen, van goedkoop naar duur:

1. Honeypot: een verborgen veld ("website_url") dat mensen niet zien. Wie het invult is een bot;
   die krijgt de gewone bedankpagina te zien, maar er wordt niets bewaard of gemaild.
2. Tijdscontrole: het formulier draagt een ondertekend tijdstip van het laden. Wie binnen
   MIN_SECONDS verstuurt, of zonder geldig tijdstip, krijgt een foutmelding.
3. Cloudflare Turnstile: enkel actief als TURNSTILE_SITE_KEY én TURNSTILE_SECRET_KEY ingesteld
   zijn. Zonder sleutels werken de formulieren gewoon met lagen 1 en 2.
"""

import time

import requests
from django.conf import settings
from django.core import signing

HONEYPOT_FIELD = "website_url"
STAMP_FIELD = "geladen"
SALT = "wtc.antispam"
MIN_SECONDS = 3
MAX_AGE = 60 * 60 * 24  # een formulier mag een dag openstaan
TURNSTILE_VERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TURNSTILE_ORIGIN = "https://challenges.cloudflare.com"

TOO_FAST = "Dat ging wel erg snel. Controleer je antwoorden en verstuur opnieuw."
NO_STAMP = "Er liep iets mis met het formulier. Verstuur het opnieuw."
EXPIRED = "Dit formulier stond te lang open. Controleer je antwoorden en verstuur opnieuw."
NO_TURNSTILE = "Bevestig dat je geen robot bent en probeer opnieuw."


def make_stamp():
    return signing.dumps({"t": time.time()}, salt=SALT)


def is_honeypot(data):
    return bool((data.get(HONEYPOT_FIELD) or "").strip())


def timing_error(value):
    try:
        loaded = signing.loads(value or "", salt=SALT, max_age=MAX_AGE)["t"]
    except signing.SignatureExpired:
        return EXPIRED
    except (signing.BadSignature, KeyError, TypeError):
        return NO_STAMP
    if time.time() - float(loaded) < MIN_SECONDS:
        return TOO_FAST
    return None


def turnstile_enabled():
    return bool(settings.TURNSTILE_SITE_KEY and settings.TURNSTILE_SECRET_KEY)


def turnstile_ok(token, remote_ip=""):
    if not token:
        return False
    try:
        response = requests.post(
            TURNSTILE_VERIFY,
            data={"secret": settings.TURNSTILE_SECRET_KEY, "response": token, "remoteip": remote_ip or ""},
            timeout=10,
        )
        return bool(response.json().get("success"))
    except (requests.RequestException, ValueError):
        return False


def check(data, remote_ip=""):
    """Geeft een foutmelding voor de bezoeker terug, of None als alles in orde is."""
    error = timing_error(data.get(STAMP_FIELD))
    if error:
        return error
    if turnstile_enabled() and not turnstile_ok(data.get("cf-turnstile-response", ""), remote_ip):
        return NO_TURNSTILE
    return None


def client_ip(request):
    return request.headers.get("CF-Connecting-IP") or request.META.get("REMOTE_ADDR", "")


def allow_turnstile(response):
    """Laat het Turnstile-script en -kader toe in de Content-Security-Policy van deze ene pagina."""
    if not turnstile_enabled():
        return response
    from .middleware import SecurityHeadersMiddleware

    response["Content-Security-Policy"] = (
        SecurityHeadersMiddleware.PUBLIC_CSP.replace("script-src 'self'", f"script-src 'self' {TURNSTILE_ORIGIN}")
        .replace("frame-src ", f"frame-src {TURNSTILE_ORIGIN} ")
    )
    return response


class AntispamFormMixin:
    """Voor een Django-formulier: tijdscontrole en Turnstile bij het valideren.

    De honeypot zit hier bewust niet in: die moet stil genegeerd worden, en dat doet de view.
    """

    def __init__(self, *args, remote_ip=None, **kwargs):
        self.remote_ip = remote_ip
        super().__init__(*args, **kwargs)

    def clean(self):
        data = super().clean()
        error = check(self.data, self.remote_ip)
        if error:
            self.add_error(None, error)
        return data
