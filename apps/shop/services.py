"""Bedrijfslogica van de shop: winkelmandje, bestellingen, stock en mails."""

import logging
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.core.models import Clubgegevens, CyqlApp, Toegang
from apps.mails import services as mails
from apps.formulieren.services import save_submission

from .models import Order, OrderLine, Product, StockMovement, Variant

logger = logging.getLogger(__name__)
CART_KEY = "winkelmandje"


# ---------------------------------------------------------------- winkelmandje


class Cart:
    """Winkelmandje in de sessie: [{"product": id, "variants": [id, ...], "qty": n}, ...].

    Een artikel heeft één variant (de gekozen maat), een pakket één variant per onderdeel.
    """

    def __init__(self, session):
        self.session = session
        self.items = list(session.get(CART_KEY, []))

    def save(self):
        self.session[CART_KEY] = self.items
        self.session.modified = True

    def add(self, product, variants, qty=1, answers=None):
        key = {"product": product.pk, "variants": [v.pk for v in variants]}
        if answers:
            key["answers"] = answers
        for item in self.items:
            if item["product"] == key["product"] and item["variants"] == key["variants"] and item.get("answers") == answers:
                item["qty"] = 1 if product.is_membership else min(item["qty"] + qty, 20)
                break
        else:
            self.items.append({**key, "qty": qty})
        self.save()

    def update(self, index, qty):
        if 0 <= index < len(self.items):
            if qty <= 0:
                self.items.pop(index)
            else:
                self.items[index]["qty"] = min(qty, 20)
            self.save()

    def clear(self):
        self.items = []
        self.save()

    def __len__(self):
        return sum(item["qty"] for item in self.items)

    def lines(self):
        """Het mandje met de objecten erbij. Wat intussen niet meer te koop is, valt weg."""
        products = Product.objects.in_bulk([item["product"] for item in self.items])
        variant_ids = [vid for item in self.items for vid in item["variants"]]
        variants = Variant.objects.select_related("product").in_bulk(variant_ids)
        result = []
        for index, item in enumerate(self.items):
            product = products.get(item["product"])
            chosen = [variants.get(vid) for vid in item["variants"]]
            if not product or not product.is_visible or None in chosen:
                continue
            if product.is_registration:
                if product.is_closed:
                    continue
            elif not chosen or any(not v.is_active for v in chosen):
                continue
            price = product.current_price()
            result.append({
                "index": index,
                "product": product,
                "variants": chosen,
                "answers": item.get("answers") or [],
                "qty": item["qty"],
                "price": price,
                "total": price * item["qty"],
                "preorder": any(v.available < item["qty"] for v in chosen),
            })
        return result

    def total(self, lines=None):
        return sum((line["total"] for line in (lines or self.lines())), Decimal("0"))


# ---------------------------------------------------------------- bestellingen


@transaction.atomic
def create_order(cart_lines, name, email, phone="", note=""):
    order = Order.objects.create(name=name, email=email.strip().lower(), phone=phone, note=note)
    total = Decimal("0")
    for line in cart_lines:
        product, qty = line["product"], line["qty"]
        price = product.current_price()
        total += price * qty
        if product.is_registration:
            OrderLine.objects.create(
                order=order, product=product, title=product.title, quantity=qty, unit_price=price,
                answers=line.get("answers") or [],
            )
        elif product.is_package:
            # De prijs van het pakket staat op het eerste onderdeel; de andere onderdelen staan op 0.
            for position, variant in enumerate(line["variants"]):
                OrderLine.objects.create(
                    order=order, product=variant.product, variant=variant, package=product,
                    title=f"{product.title}: {variant.product.title}", size=variant.label, quantity=qty,
                    unit_price=price if position == 0 else Decimal("0"),
                    is_preorder=variant.available < qty,
                )
        else:
            variant = line["variants"][0]
            OrderLine.objects.create(
                order=order, product=product, variant=variant, title=product.title, size=variant.label,
                quantity=qty, unit_price=price, is_preorder=variant.available < qty,
            )
    order.total = total
    order.save(update_fields=["total"])
    return order


def mark_paid(order, payment_intent=""):
    """Na de bevestiging van Stripe. Kan meer dan eens binnenkomen: enkel de eerste keer telt."""
    with transaction.atomic():
        updated = Order.objects.filter(pk=order.pk, status__in=[Order.PENDING, Order.EXPIRED]).update(
            status=Order.PAID, paid_at=timezone.now(), stripe_payment_intent=payment_intent
        )
    if not updated:
        return False
    order.refresh_from_db()
    lines = list(order.lines.select_related("product", "product__form"))
    if not any(line.variant_id for line in lines):
        # Enkel inschrijvingen: niets te leveren.
        Order.objects.filter(pk=order.pk).update(status=Order.DELIVERED, delivered_at=timezone.now())
        order.refresh_from_db()
    send_order_mails(order)
    for line in lines:
        if line.product.is_registration and line.product.form_id:
            if line.product.is_membership:
                # Per persoon een antwoord; de besteller kan iemand anders zijn dan wie aansluit.
                answers = [["Aansluiting", line.title], ["Besteld door", order.name]] + line.answers
            else:
                answers = [["Naam", order.name], ["Gsm", order.phone], ["Aantal", line.quantity]] + line.answers
            save_submission(line.product.form, answers, email=order.email, order_number=order.number,
                            send_confirmation=False)
    if any(line.product.is_membership for line in lines):
        send_membership_mail(order)
    return True


def membership_problem(cart_lines):
    """Een 2e aansluiting of gezinsaansluiting kan enkel samen met een 1e aansluiting. Geeft de foutmelding of None."""
    memberships = [line["product"] for line in cart_lines if line["product"].is_membership]
    dependent = [p for p in memberships if p.requires_main]
    if dependent and not any(not p.requires_main for p in memberships):
        names = " en ".join(sorted({p.title for p in dependent}))
        main = next((p.title for p in Product.objects.filter(kind=Product.KIND_MEMBERSHIP, requires_main=False,
                                                              is_visible=True)), "een 1e aansluiting")
        return f"{names} kan enkel samen met een {main}. Voeg die ook toe aan je winkelmandje."
    return None


def mark_failed(order, status=Order.CANCELLED):
    Order.objects.filter(pk=order.pk, status=Order.PENDING).update(status=status)


def expire_pending(now=None):
    now = now or timezone.now()
    return Order.objects.filter(status=Order.PENDING, expires_at__lte=now).update(status=Order.EXPIRED)


def mark_ready(order, user):
    order.status = Order.READY
    order.ready_at = timezone.now()
    order.handled_by = user
    order.save(update_fields=["status", "ready_at", "handled_by"])
    send_ready_mail(order)


@transaction.atomic
def mark_delivered(order, user):
    if order.status not in Order.OPEN:
        return False
    for line in order.lines.select_related("variant"):
        if line.variant_id:
            adjust_stock(line.variant, -line.quantity, f"Geleverd: bestelling {order.number}", user, order=order)
    order.status = Order.DELIVERED
    order.delivered_at = timezone.now()
    order.handled_by = user
    order.save(update_fields=["status", "delivered_at", "handled_by"])
    return True


def mark_not_collected(order, user):
    """Niet afgehaald: de reservatie vervalt, de kledij is weer beschikbaar voor anderen."""
    if not order.can_mark_not_collected:
        return False
    order.status = Order.NOT_COLLECTED
    order.handled_by = user
    order.save(update_fields=["status", "handled_by"])
    return True


@transaction.atomic
def remove_line(order, line, user):
    """Een artikel uit een openstaande bestelling halen, bv. de kousen uit een pakket.

    De reservatie vervalt meteen. Het betaalde bedrag blijft staan: terugbetalen doet de
    penningmeester in Stripe. Wat er weg is, komt in de opmerking van de bestelling.
    """
    if order.status not in Order.OPEN or not line.variant_id or line.order_id != order.pk:
        return False
    if order.lines.exclude(pk=line.pk).count() == 0:
        return False
    if line.unit_price and line.package_id:
        # De pakketprijs staat op het eerste onderdeel: schuif die door naar een ander onderdeel.
        other = order.lines.filter(package_id=line.package_id).exclude(pk=line.pk).first()
        if other:
            other.unit_price = line.unit_price
            other.save(update_fields=["unit_price"])
    who = (user.get_full_name() or user.email or user.username) if user else "beheer"
    size = f" {line.size}" if line.size else ""
    remark = f"[{timezone.localdate():%d/%m/%Y}] {line.quantity}× {line.title}{size} verwijderd door {who}."
    order.note = f"{order.note}\n{remark}".strip()
    order.handled_by = user
    order.save(update_fields=["note", "handled_by"])
    line.delete()
    return True


# ---------------------------------------------------------------- stock


@transaction.atomic
def adjust_stock(variant, delta, reason, user=None, order=None):
    Variant.objects.filter(pk=variant.pk).update(stock=F("stock") + delta)
    variant.refresh_from_db(fields=["stock"])
    return StockMovement.objects.create(
        variant=variant, delta=delta, stock_after=variant.stock, reason=reason, user=user, order=order
    )


# ---------------------------------------------------------------- mails
# De teksten pas je aan in het menu E-mails; zie apps/mails/registry.py voor wanneer welke mail vertrekt.


def _context(order):
    lines = list(order.lines.select_related("product"))
    extra_texts = []
    for line in lines:
        text = (line.product.confirmation_text or "").strip()
        if text and text not in extra_texts:
            extra_texts.append(text)
    return {
        "order": order,
        "lines": lines,
        "extra_texts": extra_texts,
        "club": Clubgegevens.load(),
        "cyql": CyqlApp.load(),
        "base_url": settings.WAGTAILADMIN_BASE_URL,
    }


def send_confirmation_mail(order):
    return mails.send("order_confirmation", [order.email], _context(order), object_id=order.pk)


def send_stock_mail(order):
    stock_emails = sorted(Toegang.load().stock_addresses())
    if not order.has_goods:
        return False
    return mails.send("order_new", stock_emails, _context(order), reply_to=[order.email], object_id=order.pk)


def send_ready_mail(order):
    return mails.send("order_ready", [order.email], _context(order), object_id=order.pk)


def send_membership_mail(order):
    """Nieuw lid: uitnodigingslink voor Cyql. Het bestuur keurt de aanmelding daarna goed in Cyql."""
    return mails.send("membership_welcome", [order.email], _context(order), object_id=order.pk)


def send_order_mails(order):
    send_confirmation_mail(order)
    send_stock_mail(order)
