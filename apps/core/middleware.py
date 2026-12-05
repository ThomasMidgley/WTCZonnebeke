from django.conf import settings
from django.db import connection
from django.http.request import split_domain_port, validate_host
from django.http import HttpResponse, HttpResponsePermanentRedirect


class HealthCheckMiddleware:
    """Beantwoordt /gezond/ vóór de controle op ALLOWED_HOSTS.

    De healthcheck van Docker vraagt http://127.0.0.1:8000/gezond/, en dat adres
    staat (terecht) niet in ALLOWED_HOSTS. Daarom staat deze middleware vooraan.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path == "/gezond/":
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            return HttpResponse("ok", content_type="text/plain")
        return self.get_response(request)


class CanonicalHostMiddleware:
    """Stuurt elk ander domein (wtczonnebeke.be, wtc-zonnebeke.be zonder www) door naar CANONICAL_HOST.

    Zo hoeft Cloudflare enkel alle domeinen naar de container te sturen; de website zelf
    zorgt voor één adres (goed voor Google, Stripe-terugkeer en de aanmelding via Microsoft).
    De Stripe-webhook en de healthcheck worden nooit doorgestuurd: een POST overleeft geen 301.
    """

    EXEMPT_PATHS = ("/stripe/webhook/", "/gezond/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        canonical = settings.CANONICAL_HOST
        if canonical and not request.path.startswith(self.EXEMPT_PATHS):
            domain, _port = split_domain_port(request.META.get("HTTP_HOST", ""))
            # Enkel domeinen die we zelf aanvaarden; een vreemde Host krijgt gewoon de 400 van Django.
            if domain and domain != canonical and validate_host(domain, settings.ALLOWED_HOSTS):
                return HttpResponsePermanentRedirect(f"https://{canonical}{request.get_full_path()}")
        return self.get_response(request)


class LegacyPathMiddleware:
    """Herstelt links van de oude site die een backslash voor het pad hadden (/%5Cpagina/170)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        if path.startswith("/\\"):
            clean = "/" + path.lstrip("/\\")
            query = request.META.get("QUERY_STRING")
            return HttpResponsePermanentRedirect(clean + (f"?{query}" if query else ""))
        return self.get_response(request)


class SecurityHeadersMiddleware:
    """Strikte Content-Security-Policy voor de publieke site (niet voor de Wagtail-beheeromgeving)."""

    PUBLIC_CSP = "; ".join(
        [
            "default-src 'self'",
            "img-src 'self' data:",
            "style-src 'self' 'unsafe-inline'",
            "script-src 'self'",
            "frame-src https://www.youtube-nocookie.com",
            # Na het afrekenen sturen we de browser door naar de betaalpagina van Stripe.
            "form-action 'self' https://checkout.stripe.com",
            "base-uri 'self'",
            "frame-ancestors 'self'",
        ]
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not request.path.startswith(("/admin/", "/accounts/")):
            response.setdefault("Content-Security-Policy", self.PUBLIC_CSP)
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        return response
