"""
PDF report generator: turns a SeniorAnalystOutput into a research PDF
using reportlab.

Output filename is set by the caller (typically
{cfg.FIRM.short_name}_{TICKER}_{YYYY-MM-DD}.pdf).

Design notes:
- Pure reportlab (no matplotlib, no PIL). Tables for football-field,
  paragraphs for body. Cleaner deploy on Windows.
- Markdown -> HTML (via the `markdown` package) -> reportlab flowables.
  Reportlab Paragraph accepts a HTML-like mini-language natively
  (<b>, <i>, <font>, <para>) so much of the markdown maps directly.
- Page header on every page after the cover: small "{short_name} | TICKER | DATE".
- Citation appendix grouped by source type, monospace URLs.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable, Optional

import markdown as md_lib
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    HRFlowable,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

import config as cfg
from src.tools.schemas import Citation, SeniorAnalystOutput

logger = logging.getLogger("research.pdf")


# ── Styles ────────────────────────────────────────────────────────────────

def _styles() -> dict:
    base = getSampleStyleSheet()
    s = {}
    # Cover styles
    s["cover_firm"] = ParagraphStyle(
        "cover_firm", parent=base["Normal"],
        fontName="Helvetica-Bold", fontSize=14, textColor=colors.HexColor("#1a1a1a"),
        spaceAfter=4, alignment=TA_LEFT,
    )
    s["cover_tagline"] = ParagraphStyle(
        "cover_tagline", parent=base["Normal"],
        fontName="Helvetica-Oblique", fontSize=10,
        textColor=colors.HexColor("#666666"), spaceAfter=24,
    )
    s["cover_ticker"] = ParagraphStyle(
        "cover_ticker", parent=base["Normal"],
        fontName="Helvetica-Bold", fontSize=36,
        textColor=colors.HexColor("#0b3d91"), spaceBefore=20, spaceAfter=6,
    )
    s["cover_company"] = ParagraphStyle(
        "cover_company", parent=base["Normal"],
        fontName="Helvetica", fontSize=18,
        textColor=colors.HexColor("#333333"), spaceAfter=22,
    )
    s["cover_thesis"] = ParagraphStyle(
        "cover_thesis", parent=base["Normal"],
        fontName="Helvetica-Oblique", fontSize=13, leading=18,
        textColor=colors.HexColor("#222222"), spaceBefore=18, spaceAfter=24,
    )
    s["cover_meta"] = ParagraphStyle(
        "cover_meta", parent=base["Normal"],
        fontName="Helvetica", fontSize=10, leading=14,
        textColor=colors.HexColor("#444444"),
    )

    # Body styles
    s["h1"] = ParagraphStyle(
        "h1", parent=base["Heading1"],
        fontName="Helvetica-Bold", fontSize=18, leading=22,
        textColor=colors.HexColor("#0b3d91"),
        spaceBefore=18, spaceAfter=10,
    )
    s["h2"] = ParagraphStyle(
        "h2", parent=base["Heading2"],
        fontName="Helvetica-Bold", fontSize=14, leading=18,
        textColor=colors.HexColor("#0b3d91"),
        spaceBefore=14, spaceAfter=6,
    )
    s["h3"] = ParagraphStyle(
        "h3", parent=base["Heading3"],
        fontName="Helvetica-Bold", fontSize=11, leading=14,
        textColor=colors.HexColor("#333333"),
        spaceBefore=10, spaceAfter=4,
    )
    s["body"] = ParagraphStyle(
        "body", parent=base["BodyText"],
        fontName="Helvetica", fontSize=10, leading=14,
        textColor=colors.HexColor("#1a1a1a"),
        spaceAfter=8, alignment=TA_JUSTIFY,
    )
    s["bullet"] = ParagraphStyle(
        "bullet", parent=base["BodyText"],
        fontName="Helvetica", fontSize=10, leading=14,
        textColor=colors.HexColor("#1a1a1a"),
        leftIndent=18, bulletIndent=6, spaceAfter=3,
    )
    s["citation_group"] = ParagraphStyle(
        "citation_group", parent=base["Normal"],
        fontName="Helvetica-Bold", fontSize=10, textColor=colors.HexColor("#0b3d91"),
        spaceBefore=10, spaceAfter=4,
    )
    s["citation"] = ParagraphStyle(
        "citation", parent=base["Normal"],
        fontName="Helvetica", fontSize=9, leading=12,
        textColor=colors.HexColor("#333333"),
        leftIndent=16, bulletIndent=4, spaceAfter=3,
    )
    s["citation_url"] = ParagraphStyle(
        "citation_url", parent=s["citation"],
        fontName="Courier", fontSize=8, textColor=colors.HexColor("#666666"),
    )
    return s


# ── Markdown → flowable converter ─────────────────────────────────────────

class _MdFlowableBuilder(HTMLParser):
    """Walk markdown-rendered HTML and emit reportlab flowables.

    Handles: h1-h3, p, ul/ol/li, strong/em (passthrough as <b>/<i>),
    hr, code (inline), pre/code (block), simple tables.
    """

    def __init__(self, styles: dict):
        super().__init__(convert_charrefs=True)
        self.styles = styles
        self.flow: list = []
        self._text_buf: list[str] = []
        self._tag_stack: list[str] = []
        self._list_stack: list[str] = []   # 'ul' or 'ol'
        self._list_counters: list[int] = []
        # Table accumulator
        self._in_table = False
        self._table_rows: list[list[str]] = []
        self._current_row: list[str] = []
        self._in_thead = False
        self._has_header = False

    # ── HTMLParser callbacks ──────────────────────────────────────
    def handle_starttag(self, tag, attrs):
        if tag in ("strong", "b"):
            self._text_buf.append("<b>")
        elif tag in ("em", "i"):
            self._text_buf.append("<i>")
        elif tag == "code":
            self._text_buf.append('<font face="Courier" size="9">')
        elif tag == "br":
            self._text_buf.append("<br/>")
        elif tag in ("h1", "h2", "h3", "h4", "p", "li"):
            self._flush_text()
            self._tag_stack.append(tag)
        elif tag == "ul":
            self._flush_text()
            self._list_stack.append("ul")
            self._list_counters.append(0)
        elif tag == "ol":
            self._flush_text()
            self._list_stack.append("ol")
            self._list_counters.append(0)
        elif tag == "hr":
            self._flush_text()
            self.flow.append(HRFlowable(width="100%",
                                        thickness=0.5,
                                        color=colors.HexColor("#cccccc"),
                                        spaceBefore=10, spaceAfter=10))
        elif tag == "table":
            self._flush_text()
            self._in_table = True
            self._table_rows = []
            self._current_row = []
            self._has_header = False
        elif tag == "thead":
            self._in_thead = True
            self._has_header = True
        elif tag in ("tr", "tbody"):
            self._current_row = []
        elif tag in ("th", "td"):
            self._text_buf = []  # fresh cell text
            self._tag_stack.append(tag)
        elif tag == "a":
            href = dict(attrs).get("href", "")
            if href:
                self._text_buf.append(f'<link href="{_xml_escape(href)}" color="#0b3d91">')

    def handle_endtag(self, tag):
        if tag in ("strong", "b"):
            self._text_buf.append("</b>")
        elif tag in ("em", "i"):
            self._text_buf.append("</i>")
        elif tag == "code":
            self._text_buf.append("</font>")
        elif tag == "a":
            self._text_buf.append("</link>")
        elif tag in ("h1", "h2", "h3", "h4"):
            text = self._consume_text()
            style_key = {"h1": "h1", "h2": "h2", "h3": "h3", "h4": "h3"}[tag]
            self.flow.append(Paragraph(text, self.styles[style_key]))
            if self._tag_stack and self._tag_stack[-1] == tag:
                self._tag_stack.pop()
        elif tag == "p":
            text = self._consume_text()
            if text.strip():
                self.flow.append(Paragraph(text, self.styles["body"]))
            if self._tag_stack and self._tag_stack[-1] == "p":
                self._tag_stack.pop()
        elif tag == "li":
            text = self._consume_text()
            # Determine bullet marker
            if self._list_stack and self._list_stack[-1] == "ol":
                self._list_counters[-1] += 1
                marker = f"{self._list_counters[-1]}."
            else:
                marker = "•"
            self.flow.append(Paragraph(f"{marker} {text}", self.styles["bullet"]))
            if self._tag_stack and self._tag_stack[-1] == "li":
                self._tag_stack.pop()
        elif tag in ("ul", "ol"):
            if self._list_stack:
                self._list_stack.pop()
                self._list_counters.pop()
            self.flow.append(Spacer(1, 4))
        elif tag in ("th", "td"):
            cell_text = self._consume_text().strip()
            self._current_row.append(cell_text)
            if self._tag_stack and self._tag_stack[-1] == tag:
                self._tag_stack.pop()
        elif tag == "tr":
            if self._current_row:
                self._table_rows.append(self._current_row)
                self._current_row = []
        elif tag == "thead":
            self._in_thead = False
        elif tag == "table":
            self._emit_table()
            self._in_table = False
            self._table_rows = []
            self._current_row = []
            self._has_header = False

    def handle_data(self, data):
        if not data:
            return
        # Inside a code-block (<pre>) just keep text; reportlab doesn't need
        # special handling for our purposes.
        self._text_buf.append(_xml_escape(data))

    # ── helpers ──────────────────────────────────────────────────
    def _flush_text(self):
        # Drop any orphan text from between block tags
        self._text_buf = []

    def _consume_text(self) -> str:
        t = "".join(self._text_buf)
        self._text_buf = []
        return t

    def _emit_table(self):
        if not self._table_rows:
            return
        # Auto width: 6.5" available, divide evenly
        n_cols = max(len(r) for r in self._table_rows)
        col_w = (6.5 * inch) / n_cols
        # Build Paragraphs in cells so long text wraps
        cell_style = ParagraphStyle("cell", parent=self.styles["body"],
                                    fontSize=9, leading=12, spaceAfter=0,
                                    alignment=TA_LEFT)
        header_style = ParagraphStyle("hcell", parent=cell_style,
                                      fontName="Helvetica-Bold",
                                      textColor=colors.white)
        rendered = []
        for i, row in enumerate(self._table_rows):
            # Normalise row width
            row = row + [""] * (n_cols - len(row))
            if i == 0 and self._has_header:
                rendered.append([Paragraph(c, header_style) for c in row])
            else:
                rendered.append([Paragraph(c, cell_style) for c in row])

        t = Table(rendered, colWidths=[col_w] * n_cols, repeatRows=1 if self._has_header else 0)
        style_cmds = [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("GRID",   (0, 0), (-1, -1), 0.25, colors.HexColor("#cccccc")),
            ("LEFTPADDING",  (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING",   (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING",(0, 0), (-1, -1), 3),
        ]
        if self._has_header:
            style_cmds.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0b3d91")))
        else:
            style_cmds.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f0f0f0")))
        t.setStyle(TableStyle(style_cmds))
        self.flow.append(Spacer(1, 4))
        self.flow.append(t)
        self.flow.append(Spacer(1, 6))


def _xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;"))


def _markdown_to_flowables(md_text: str, styles: dict) -> list:
    """Convert markdown text to a list of reportlab flowables."""
    if not md_text:
        return []
    # Enable tables + fenced code so the Senior's pipe tables render.
    html = md_lib.markdown(md_text, extensions=["tables", "fenced_code"])
    builder = _MdFlowableBuilder(styles)
    builder.feed(html)
    # Flush any trailing text as a final paragraph
    trailing = builder._consume_text().strip()
    if trailing:
        builder.flow.append(Paragraph(trailing, styles["body"]))
    return builder.flow


# ── Cover page ────────────────────────────────────────────────────────────

def _cover_flowables(output: SeniorAnalystOutput, styles: dict) -> list:
    firm = cfg.FIRM
    today_str = datetime.now().strftime("%B %d, %Y")
    rating_str = (output.rating or "n/a").upper()
    conv = (output.conviction or "medium").upper()
    pt = output.price_target_range
    pt_str = (f"${pt[0]:,.2f} – ${pt[1]:,.2f}" if pt else "n/a")

    f = []
    f.append(Paragraph(firm.name, styles["cover_firm"]))
    f.append(Paragraph(getattr(firm, "tagline", "") or "Independent Equity Research",
                       styles["cover_tagline"]))
    f.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#0b3d91"),
                        spaceBefore=4, spaceAfter=30))

    f.append(Paragraph(output.ticker or "RESEARCH NOTE", styles["cover_ticker"]))
    f.append(Paragraph(_xml_escape(output.one_line_thesis or ""),
                       styles["cover_thesis"]))

    # Metadata table — Rating / Conviction / Price Target / Date
    meta_rows = [
        ["Rating",       rating_str],
        ["Conviction",   conv],
        ["Price Target", pt_str],
        ["Date",         today_str],
        ["Director",     getattr(firm, "director", "") or ""],
    ]
    rating_color = {
        "BUY":  colors.HexColor("#1a7f37"),
        "HOLD": colors.HexColor("#6c757d"),
        "SELL": colors.HexColor("#cf222e"),
    }.get(rating_str, colors.HexColor("#6c757d"))

    meta_table = Table(meta_rows, colWidths=[1.5 * inch, 4.5 * inch])
    meta_table.setStyle(TableStyle([
        ("FONTNAME",    (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME",    (1, 0), (1, -1), "Helvetica"),
        ("FONTSIZE",    (0, 0), (-1, -1), 10),
        ("TEXTCOLOR",   (0, 0), (0, -1), colors.HexColor("#666666")),
        ("TEXTCOLOR",   (1, 0), (1, 0),  rating_color),
        ("FONTNAME",    (1, 0), (1, 0),  "Helvetica-Bold"),
        ("FONTSIZE",    (1, 0), (1, 0),  12),
        ("TOPPADDING",  (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING",(0, 0), (-1, -1), 6),
        ("LINEBELOW",   (0, 0), (-1, -1), 0.25, colors.HexColor("#dddddd")),
    ]))
    f.append(meta_table)

    f.append(Spacer(1, 36))
    f.append(Paragraph("Confidential — for internal use only. Not investment advice.",
                       styles["cover_meta"]))
    f.append(PageBreak())
    return f


# ── Citation appendix ────────────────────────────────────────────────────

def _citation_flowables(citations: list[Citation], styles: dict) -> list:
    f = [PageBreak(), Paragraph("Citation Appendix", styles["h1"])]
    if not citations:
        f.append(Paragraph("No citations recorded.", styles["body"]))
        return f

    grouped: dict[str, list[Citation]] = {}
    for c in citations:
        prefix = (c.source or "other").split(":", 1)[0]
        grouped.setdefault(prefix, []).append(c)

    order = ["yfinance", "fred", "chromadb", "berkshire_letter", "investment_book",
             "cfa_material", "web", "news", "other"]
    sorted_groups = sorted(grouped.keys(),
                           key=lambda k: order.index(k) if k in order else 99)

    for group in sorted_groups:
        f.append(Paragraph(group.upper(), styles["citation_group"]))
        for i, c in enumerate(grouped[group], 1):
            line = f"<b>[{i}]</b> {_xml_escape(c.source or '(no source)')}"
            if c.snippet:
                line += f" — <i>{_xml_escape(c.snippet[:240])}{'...' if len(c.snippet) > 240 else ''}</i>"
            f.append(Paragraph(line, styles["citation"]))
            if c.url:
                f.append(Paragraph(_xml_escape(c.url), styles["citation_url"]))
    return f


# ── Page header / footer ─────────────────────────────────────────────────

def _make_page_decorator(output: SeniorAnalystOutput):
    firm_short = (getattr(cfg.FIRM, "short_name", None) or "FIRM").upper()
    ticker = output.ticker or "RESEARCH"
    date_str = datetime.now().strftime("%Y-%m-%d")

    def _on_page(canvas, doc):
        canvas.saveState()
        # Skip header on cover page (page 1)
        if doc.page > 1:
            canvas.setFont("Helvetica", 8)
            canvas.setFillColor(colors.HexColor("#888888"))
            canvas.drawString(0.75 * inch, 10.5 * inch,
                              f"{firm_short}  |  {ticker}  |  {date_str}")
            canvas.line(0.75 * inch, 10.4 * inch, 7.75 * inch, 10.4 * inch)
        # Footer with page number (skip on cover too)
        if doc.page > 1:
            canvas.setFont("Helvetica", 8)
            canvas.setFillColor(colors.HexColor("#888888"))
            canvas.drawRightString(7.75 * inch, 0.4 * inch,
                                   f"Page {doc.page - 1}")
            canvas.drawString(0.75 * inch, 0.4 * inch,
                              "Confidential — internal research")
        canvas.restoreState()
    return _on_page


# ── Main entry point ─────────────────────────────────────────────────────

def render_report(output: SeniorAnalystOutput, out_path: Path) -> Path:
    """Render a SeniorAnalystOutput as a PDF research note at `out_path`."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    styles = _styles()
    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=LETTER,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
        topMargin=1.0 * inch,
        bottomMargin=0.75 * inch,
        title=f"{cfg.FIRM.short_name} — {output.ticker} Research",
        author=getattr(cfg.FIRM, "director", "") or cfg.FIRM.name,
    )

    story = []
    story.extend(_cover_flowables(output, styles))
    story.extend(_markdown_to_flowables(output.markdown_body, styles))
    story.extend(_citation_flowables(output.citation_appendix, styles))

    page_decorator = _make_page_decorator(output)
    doc.build(story, onFirstPage=page_decorator, onLaterPages=page_decorator)
    logger.info("PDF written: %s (%d bytes)", out_path, out_path.stat().st_size)
    return out_path
