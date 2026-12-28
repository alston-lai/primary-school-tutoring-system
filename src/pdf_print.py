from __future__ import annotations

import os
from functools import lru_cache
from html import escape
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph as WordParagraph

from .task_cancellation import TaskCancellation


@lru_cache(maxsize=1)
def _register_font() -> str:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont, TTFError

    candidates = [
        os.getenv("TUTORING_PDF_FONT"),
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        "C:/Windows/Fonts/msyh.ttc",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            try:
                pdfmetrics.registerFont(TTFont("Tutoring", candidate))
            except (TTFError, OSError):
                continue
            pdfmetrics.registerFontFamily(
                "Tutoring", normal="Tutoring", bold="Tutoring", italic="Tutoring", boldItalic="Tutoring",
            )
            return "Tutoring"
    raise ValueError("找不到可嵌入的中文 TrueType 字体，请通过 TUTORING_PDF_FONT 指定字体路径")


def render_pdf(source: Path, destination: Path, cancellation: TaskCancellation | None = None) -> None:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import LayoutError, LongTable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    font = _register_font()
    document = Document(source)
    section = document.sections[0]
    layout = SimpleDocTemplate(
        str(destination), title=source.stem,
        pagesize=(section.page_width.pt, section.page_height.pt),
        topMargin=section.top_margin.pt, bottomMargin=section.bottom_margin.pt,
        leftMargin=section.left_margin.pt, rightMargin=section.right_margin.pt,
    )
    body = ParagraphStyle(
        "body", fontName=font, fontSize=11, leading=16, spaceAfter=5, wordWrap="CJK",
        textColor=colors.HexColor("#19273b"),
    )
    heading = {"Title": 22, "Heading 1": 16, "Heading 2": 13, "Heading 3": 11}

    def paragraph(block: WordParagraph):
        name = block.style.name
        fmt = block.paragraph_format
        style = ParagraphStyle(name, parent=body)
        if name in heading:
            style.fontSize = heading[name]
            style.leading = style.fontSize * 1.35
            style.spaceBefore = 12
            style.keepWithNext = True
            style.textColor = colors.HexColor("#244871")
        elif name == "Caption":
            style.fontSize = 9
            style.textColor = colors.HexColor("#53677e")
        elif name.startswith("List Bullet"):
            style.leftIndent = 10
        if block.alignment == WD_ALIGN_PARAGRAPH.CENTER:
            style.alignment = TA_CENTER
        elif block.alignment == WD_ALIGN_PARAGRAPH.RIGHT:
            style.alignment = TA_RIGHT
        if fmt.keep_with_next is not None:
            style.keepWithNext = fmt.keep_with_next

        chunks = []
        for run in block.runs:
            content = escape(run.text).replace("\n", "<br/>")
            if run.font.superscript:
                content = f"<super>{content}</super>"
            if run.font.subscript:
                content = f"<sub>{content}</sub>"
            chunks.append(content)
        text = "".join(chunks)
        if name.startswith("List Bullet"):
            text = "• " + text
        return Paragraph(text, style) if text.strip() else Spacer(1, 5)

    flow = []
    for block in document.iter_inner_content():
        if cancellation:
            cancellation.check()
        if isinstance(block, WordParagraph):
            if block.paragraph_format.page_break_before:
                flow.append(PageBreak())
            manual_break = any(br.get(qn("w:type")) == "page" for br in block._p.iter(qn("w:br")))
            if block.text.strip() or not manual_break:
                flow.append(paragraph(block))
            if manual_break:
                flow.append(PageBreak())
            continue

        widths = [column.width.pt if column.width else 1 for column in block.columns]
        if not widths or not block.rows:
            continue
        rows, spans = [], []
        for row_number, row in enumerate(block.rows):
            cells = []
            previous = None
            for column, cell in enumerate(row.cells):
                if cell._tc is previous:
                    cells.append("")
                    continue
                previous = cell._tc
                last_column = column + cell.grid_span - 1
                if last_column > column:
                    spans.append(("SPAN", (column, row_number), (last_column, row_number)))
                cells.append([paragraph(item) for item in cell.paragraphs])
            rows.append(cells)
        width = layout.width - 12
        table = LongTable(
            rows, colWidths=[width * item / sum(widths) for item in widths],
            hAlign="LEFT", splitInRow=1,
        )
        table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#edf3f9")),
            ("GRID", (0, 0), (-1, -1), 0.45, colors.HexColor("#d6e1ec")),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            *spans,
        ]))
        flow.extend([table, Spacer(1, 7)])

    def footer(canvas, page):
        if cancellation:
            cancellation.check()
        canvas.setFont(font, 9)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawRightString(page.pagesize[0] - page.rightMargin, page.bottomMargin / 2, str(page.page))

    try:
        layout.build(flow, onFirstPage=footer, onLaterPages=footer)
    except LayoutError as exc:
        raise ValueError("教材包含无法在页面内排下的内容") from exc
