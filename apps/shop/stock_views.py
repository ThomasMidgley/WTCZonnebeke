"""Mobiele stockomgeving voor de kledijverantwoordelijke (/stock/), als app op het startscherm (PWA)."""

from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
import csv
import io

from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.views.decorators.http import require_POST

from apps.accounts.roles import STOCK_GROUP

from . import services
from .models import SIZES, Order, Product, StockMovement, Variant


def can_manage_stock(user):
    return user.is_active and (user.is_superuser or user.groups.filter(name=STOCK_GROUP).exists())


def stock_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not can_manage_stock(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper


@stock_required
def to_deliver(request):
    orders = Order.objects.filter(status__in=Order.OPEN).prefetch_related("lines").order_by("paid_at")
    return render(request, "stock/to_deliver.html", {"orders": orders, "tab": "leveren"})


@stock_required
def order_detail(request, pk):
    order = get_object_or_404(Order.objects.prefetch_related("lines"), pk=pk)
    can_remove = order.status in Order.OPEN and len(order.lines.all()) > 1
    return render(request, "stock/order.html", {"order": order, "tab": "leveren", "can_remove": can_remove})


@stock_required
@require_POST
def order_action(request, pk, action):
    order = get_object_or_404(Order, pk=pk)
    if action == "klaar" and order.status == Order.PAID:
        services.mark_ready(order, request.user)
        messages.success(request, f"{order.name} krijgt een mail dat de bestelling klaarligt.")
    elif action == "geleverd" and services.mark_delivered(order, request.user):
        messages.success(request, f"Bestelling {order.number} is geleverd. De stock is bijgewerkt.")
        return redirect("stock:to_deliver")
    elif action == "niet-afgehaald" and services.mark_not_collected(order, request.user):
        messages.success(request, f"Bestelling {order.number} is niet afgehaald. De kledij is weer beschikbaar.")
        return redirect("stock:to_deliver")
    else:
        messages.error(request, "Dat kan niet voor deze bestelling.")
    return redirect("stock:order", pk=order.pk)


@stock_required
@require_POST
def remove_line(request, pk, line_pk):
    order = get_object_or_404(Order, pk=pk)
    line = get_object_or_404(order.lines, pk=line_pk)
    title = line.title
    if services.remove_line(order, line, request.user):
        messages.success(request, f"{title} is uit bestelling {order.number} gehaald en weer vrij in de stock.")
    else:
        messages.error(request, "Dat kan niet voor deze bestelling.")
    return redirect("stock:order", pk=order.pk)


@stock_required
def stock_overview(request):
    products = list(Product.objects.filter(kind=Product.KIND_ARTICLE).select_related("image"))
    sections = [
        {"title": title, "products": [p for p in products if p.category == key]}
        for key, title in Product.ARTICLE_CATEGORIES
    ]
    sections = [section for section in sections if section["products"]]
    return render(request, "stock/stock.html", {"sections": sections, "tab": "stock"})


def size_table(product):
    """Maattabel: XS tot XXXL, daarna eventuele andere maten."""
    variants = [v for v in product.variants.all() if v.is_active]
    order = {size: index for index, size in enumerate(SIZES)}
    return sorted(variants, key=lambda v: (order.get(v.size.upper(), len(SIZES)), v.sort_order))


@stock_required
def stock_product(request, pk):
    product = get_object_or_404(Product, pk=pk, kind=Product.KIND_ARTICLE)
    product.ensure_variant()
    return render(request, "stock/product.html", {"product": product, "variants": size_table(product), "tab": "stock"})


def to_order():
    """Wat bij Bioracer besteld moet worden: per maat het tekort na de openstaande bestellingen.

    Tekort = gereserveerd (betaald, klaargelegd of aan het afrekenen) min wat in de kast ligt.
    Geeft een lijst van artikels met hun maten en de bestellingen die erop wachten.
    """
    from .models import OrderLine

    articles = []
    products = Product.objects.filter(kind=Product.KIND_ARTICLE).prefetch_related("variants")
    for product in products:
        sizes = []
        for variant in size_table(product):
            short = -variant.available
            if short > 0:
                orders = sorted({
                    line.order.number for line in
                    OrderLine.objects.reserving().filter(variant=variant).select_related("order")
                })
                sizes.append({"variant": variant, "size": variant.size_display, "count": short, "orders": orders})
        if sizes:
            articles.append({"product": product, "sizes": sizes, "total": sum(s["count"] for s in sizes)})
    order = {key: index for index, (key, _) in enumerate(Product.ARTICLE_CATEGORIES)}
    articles.sort(key=lambda a: (order.get(a["product"].category, 99), a["product"].title))
    return articles


@stock_required
def order_list(request):
    articles = to_order()
    if request.GET.get("csv"):
        buffer = io.StringIO()
        buffer.write("\ufeff")  # zodat Excel de accenten juist toont
        writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
        writer.writerow(["Artikelnummer", "Artikel", "Categorie", "Maat", "Aantal", "Bestellingen"])
        for article in articles:
            product = article["product"]
            for size in article["sizes"]:
                writer.writerow([product.article_number, product.title, product.get_category_display(),
                                 size["size"], size["count"], ", ".join(size["orders"])])
        response = HttpResponse(buffer.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="te-bestellen.csv"'
        return response
    total = sum(a["total"] for a in articles)
    return render(request, "stock/order_list.html", {"articles": articles, "total": total, "tab": "bestellen"})


REASONS = [
    ("Levering Bioracer", "Levering Bioracer"),
    ("Telling", "Telling (correctie)"),
    ("Beschadigd of verloren", "Beschadigd of verloren"),
    ("Andere", "Andere"),
]


class AdjustForm(forms.Form):
    delta = forms.IntegerField(label="Hoeveel erbij (+) of eraf (−)", min_value=-500, max_value=500)
    reason = forms.ChoiceField(label="Reden", choices=[("", "Kies een reden")] + REASONS)
    detail = forms.CharField(label="Toelichting", required=False, max_length=150)

    def clean(self):
        data = super().clean()
        if data.get("delta") == 0:
            self.add_error("delta", "Geef een aantal verschillend van 0.")
        if data.get("reason") == "Andere" and not data.get("detail"):
            self.add_error("detail", "Geef kort de reden.")
        return data


@stock_required
def adjust(request, pk):
    variant = get_object_or_404(Variant.objects.select_related("product"), pk=pk)
    form = AdjustForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        reason = data["reason"] + (f": {data['detail']}" if data["detail"] else "")
        services.adjust_stock(variant, data["delta"], reason, request.user)
        messages.success(request, f"{variant}: {data['delta']:+d}, nu {variant.stock} in de kast.")
        return redirect("stock:product", pk=variant.product_id)
    movements = variant.movements.select_related("user")[:10]
    return render(request, "stock/adjust.html", {"variant": variant, "form": form, "movements": movements, "tab": "stock"})


@stock_required
def log(request):
    movements = StockMovement.objects.select_related("variant__product", "user", "order")[:100]
    return render(request, "stock/log.html", {"movements": movements, "tab": "logboek"})


def manifest(request):
    return JsonResponse(
        {
            "name": "WTC Zonnebeke stock",
            "short_name": "WTC stock",
            "start_url": "/stock/",
            "scope": "/stock/",
            "display": "standalone",
            "background_color": "#ffffff",
            "theme_color": "#231f20",
            "icons": [
                {"src": static("img/icon-192.png"), "sizes": "192x192", "type": "image/png"},
                {"src": static("img/icon-512.png"), "sizes": "512x512", "type": "image/png"},
            ],
        },
        content_type="application/manifest+json",
    )
