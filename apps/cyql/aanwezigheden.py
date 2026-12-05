"""Aanwezigheidslijst voor een rit: één A4 met alle leden uit Cyql, om af te drukken.

Per lid een kruisje in de groep waarin het rijdt (A, B28, B25, B22). Twee kolommen naast elkaar;
de rijhoogte krimpt mee met het aantal leden, zodat alles op één blad past.
"""

import io
import math

from django.contrib.staticfiles import finders
from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

GROUPS = ["A", "B28", "B25", "B22"]
MARGIN = 12 * mm
GUTTER = 6 * mm
BAND = 24 * mm
GROUP_WIDTH = 10 * mm
MAX_ROW = 7 * mm
FONT = "Helvetica"
FONT_BOLD = "Helvetica-Bold"


def logo_reader(huisstijl):
    """Een geüpload PNG- of WebP-logo; anders (of bij SVG) de PNG-versie van het standaardlogo."""
    if huisstijl.logo and not huisstijl.logo.name.lower().endswith(".svg"):
        try:
            with huisstijl.logo.open("rb") as file:
                return ImageReader(io.BytesIO(file.read()))
        except OSError:
            pass
    name = "img/logo-light-print.png" if huisstijl.on_primary == "#FFFFFF" else "img/logo-print.png"
    path = finders.find(name)
    return ImageReader(path) if path else None


def fit(text, font, size, width):
    """Te lange namen inkorten zodat ze in hun vak passen."""
    if stringWidth(text, font, size) <= width:
        return text
    while text and stringWidth(text + "…", font, size) > width:
        text = text[:-1]
    return text + "…"


def attendance_pdf(members, huisstijl):
    """members: lijst van (familienaam, voornaam). Geeft de PDF als bytes."""
    buffer = io.BytesIO()
    page_width, page_height = A4
    pdf = canvas.Canvas(buffer, pagesize=A4)
    pdf.setTitle("Aanwezigen rit")
    primary = HexColor(huisstijl.primary_color)

    # Strook met logo, zoals bovenaan op de website.
    pdf.setFillColor(primary)
    pdf.rect(0, page_height - BAND, page_width, BAND, stroke=0, fill=1)
    logo = logo_reader(huisstijl)
    if logo:
        logo_w, logo_h = logo.getSize()
        height = BAND - 8 * mm
        width = min(height * logo_w / logo_h, page_width - 2 * MARGIN)
        height = width * logo_h / logo_w
        pdf.drawImage(logo, MARGIN, page_height - BAND + (BAND - height) / 2, width, height, mask="auto")

    top = page_height - BAND - 12 * mm
    pdf.setFillColor(HexColor("#1A1A1A"))
    pdf.setFont(FONT_BOLD, 18)
    pdf.drawString(MARGIN, top, "Aanwezigen rit")
    pdf.setFont(FONT, 12)
    label_x = page_width / 2
    pdf.drawString(label_x, top, "Datum:")
    pdf.setLineWidth(0.6)
    pdf.line(label_x + stringWidth("Datum:", FONT, 12) + 3 * mm, top - 1.5 * mm, page_width - MARGIN, top - 1.5 * mm)

    # Twee kolommen: eerst links van boven naar onder, dan rechts.
    rows = max(1, math.ceil(len(members) / 2))
    table_top = top - 8 * mm
    row_h = min(MAX_ROW, (table_top - MARGIN) / (rows + 1))
    size = max(6, min(10, row_h / mm * 1.45))
    col_width = (page_width - 2 * MARGIN - GUTTER) / 2
    name_width = col_width - len(GROUPS) * GROUP_WIDTH
    halves = [members[:rows], members[rows:]]

    for index, half in enumerate(halves):
        x = MARGIN + index * (col_width + GUTTER)
        y = table_top
        # Kop
        pdf.setFillColor(primary)
        pdf.rect(x, y - row_h, col_width, row_h, stroke=0, fill=1)
        pdf.setFillColor(HexColor(huisstijl.on_primary) if huisstijl.on_primary else white)
        pdf.setFont(FONT_BOLD, size)
        baseline = y - row_h + (row_h - size * 0.7) / 2
        pdf.drawString(x + 1.5 * mm, baseline, "Lid")
        for g, group in enumerate(GROUPS):
            pdf.drawCentredString(x + name_width + (g + 0.5) * GROUP_WIDTH, baseline, group)
        # Rijen
        pdf.setFont(FONT, size)
        pdf.setStrokeColor(HexColor("#9A9A9A"))
        pdf.setLineWidth(0.4)
        for r in range(rows):
            row_top = y - (r + 1) * row_h
            if r % 2 == 1:
                pdf.setFillColor(HexColor("#F2F2F2"))
                pdf.rect(x, row_top - row_h, col_width, row_h, stroke=0, fill=1)
            if r < len(half):
                last, first = half[r]
                pdf.setFillColor(HexColor("#1A1A1A"))
                name = f"{last}, {first}" if last and first else (last or first)
                pdf.drawString(x + 1.5 * mm, row_top - row_h + (row_h - size * 0.7) / 2,
                               fit(name, FONT, size, name_width - 3 * mm))
            pdf.line(x, row_top - row_h, x + col_width, row_top - row_h)
        # Verticale lijnen voor de groepen en de rand
        bottom = y - (rows + 1) * row_h
        for g in range(len(GROUPS) + 1):
            line_x = x + name_width + g * GROUP_WIDTH
            pdf.line(line_x, y - row_h, line_x, bottom)
        pdf.rect(x, bottom, col_width, (rows + 1) * row_h, stroke=1, fill=0)

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
