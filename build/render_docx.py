"""Render the shared guide content to a polished A4 Word document."""
import re
from pathlib import Path
from docx import Document
from docx.shared import Cm, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT, WD_BREAK
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.enum.style import WD_STYLE_TYPE


def rgb(h):
    return RGBColor.from_string(h.replace("#", ""))


def set_run_font(run, size=9.5, color=None, bold=False, italic=False, font="PingFang SC"):
    run.font.name = font
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), font)
    run.font.size = Pt(size)
    run.bold = bold
    run.italic = italic
    if color:
        run.font.color.rgb = rgb(color)
    return run


def shade(el_pr, fill):
    for old in el_pr.findall(qn("w:shd")):
        el_pr.remove(old)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill.replace("#", ""))
    el_pr.append(shd)


def cell_bg(cell, fill):
    shade(cell._tc.get_or_add_tcPr(), fill)


def p_bg(p, fill):
    shade(p._p.get_or_add_pPr(), fill)


def p_border(p, edge="bottom", color="CCCCCC", size=8, space=1, val="single"):
    pPr = p._p.get_or_add_pPr()
    borders = pPr.find(qn("w:pBdr"))
    if borders is None:
        borders = OxmlElement("w:pBdr")
        pPr.append(borders)
    b = OxmlElement(f"w:{edge}")
    b.set(qn("w:val"), val)
    b.set(qn("w:sz"), str(size))
    b.set(qn("w:space"), str(space))
    b.set(qn("w:color"), color.replace("#", ""))
    borders.append(b)


def cell_margins(cell, top=120, start=150, bottom=120, end=150):
    tcPr = cell._tc.get_or_add_tcPr()
    mar = OxmlElement("w:tcMar")
    for name, val in (("top", top), ("start", start), ("bottom", bottom), ("end", end),
                      ("left", start), ("right", end)):
        e = OxmlElement(f"w:{name}")
        e.set(qn("w:w"), str(val))
        e.set(qn("w:type"), "dxa")
        mar.append(e)
    tcPr.append(mar)


def cell_border(cell, **kwargs):
    tcPr = cell._tc.get_or_add_tcPr()
    borders = tcPr.find(qn("w:tcBorders"))
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tcPr.append(borders)
    for edge, spec in kwargs.items():
        e = OxmlElement(f"w:{edge}")
        for k, v in spec.items():
            e.set(qn(f"w:{k}"), str(v))
        borders.append(e)


def table_clean(table, border="FFFFFF", size=2):
    tblPr = table._tbl.tblPr
    for old in tblPr.findall(qn("w:tblBorders")):
        tblPr.remove(old)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{edge}")
        e.set(qn("w:val"), "single" if border else "nil")
        e.set(qn("w:sz"), str(size))
        e.set(qn("w:space"), "0")
        e.set(qn("w:color"), border or "auto")
        borders.append(e)
    tblPr.append(borders)
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tblPr.append(layout)
    # remove cell margins at table level; assigned per cell
    m = OxmlElement("w:tblCellMar")
    for side in ("top", "left", "bottom", "right"):
        e = OxmlElement(f"w:{side}")
        e.set(qn("w:w"), "0")
        e.set(qn("w:type"), "dxa")
        m.append(e)
    tblPr.append(m)


def set_widths(table, widths):
    table.autofit = False
    for row in table.rows:
        for i, w in enumerate(widths):
            row.cells[i].width = Cm(w)


def no_split(row):
    trPr = row._tr.get_or_add_trPr()
    e = OxmlElement("w:cantSplit")
    trPr.append(e)


def repeat_header(row):
    trPr = row._tr.get_or_add_trPr()
    e = OxmlElement("w:tblHeader")
    trPr.append(e)


def add_rich(p, text, size=9.5, color="25333A", bold=False, accent=None, italic=False):
    """Add text, honouring **bold** segments."""
    parts = re.split(r"(\*\*.+?\*\*)", str(text))
    for seg in parts:
        if not seg:
            continue
        is_b = seg.startswith("**") and seg.endswith("**")
        s = seg[2:-2] if is_b else seg
        r = p.add_run(s)
        set_run_font(r, size=size, color=(accent if is_b and accent else color), bold=bold or is_b, italic=italic)
        if is_b and accent:
            r.font.color.rgb = rgb(accent)
    return p


def fmt_p(p, before=0, after=3, line=1.2, align=None, left=0, hanging=None, keep_next=False):
    f = p.paragraph_format
    f.space_before = Pt(before)
    f.space_after = Pt(after)
    f.line_spacing = line
    if align is not None:
        f.alignment = align
    if left is not None:
        f.left_indent = Cm(left)
    if hanging is not None:
        f.first_line_indent = Cm(-hanging)
    f.keep_with_next = keep_next
    f.widow_control = True
    return p


def new_table(doc, rows, cols, widths, border="FFFFFF", bsize=2):
    t = doc.add_table(rows=rows, cols=cols)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    table_clean(t, border=border, size=bsize)
    set_widths(t, widths)
    return t


def spacer(doc, pts=5):
    p = doc.add_paragraph()
    fmt_p(p, after=0, line=1, before=0)
    p.paragraph_format.space_after = Pt(pts)
    for r in p.runs:
        r.font.size = Pt(1)
    return p


def add_field(p, code, size=7.5, color="77858C"):
    r = p.add_run()
    set_run_font(r, size=size, color=color)
    f1 = OxmlElement("w:fldChar"); f1.set(qn("w:fldCharType"), "begin")
    it = OxmlElement("w:instrText"); it.set(qn("xml:space"), "preserve"); it.text = f" {code} "
    f2 = OxmlElement("w:fldChar"); f2.set(qn("w:fldCharType"), "end")
    r._r.append(f1); r._r.append(it); r._r.append(f2)


def setup_page(doc, d):
    th = d["theme"]
    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(1.6)
    sec.top_margin = Cm(1.55)
    sec.bottom_margin = Cm(1.45)
    sec.header_distance = Cm(0.7)
    sec.footer_distance = Cm(0.55)
    sec.different_first_page_header_footer = True

    normal = doc.styles["Normal"]
    normal.font.name = "PingFang SC"
    normal._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "PingFang SC")
    normal.font.size = Pt(9.5)
    normal.font.color.rgb = rgb("25333A")
    normal.paragraph_format.space_after = Pt(3)
    normal.paragraph_format.line_spacing = 1.2

    # Header
    h = sec.header.paragraphs[0]
    fmt_p(h, after=2, line=1)
    h.paragraph_format.tab_stops.add_tab_stop(Cm(17.8), WD_TAB_ALIGNMENT.RIGHT)
    r = h.add_run("拾光学习室   /   WEEKEND STUDY GUIDE")
    set_run_font(r, size=7.2, color=th["primary"], bold=True)
    r = h.add_run(f"\t{d['grade']} · {d['subject']}   |   {d['date']}")
    set_run_font(r, size=7.2, color="6A7A80")
    p_border(h, "bottom", th["primary"], 5, 3)

    f = sec.footer.paragraphs[0]
    fmt_p(f, after=0, line=1)
    f.paragraph_format.tab_stops.add_tab_stop(Cm(17.8), WD_TAB_ALIGNMENT.RIGHT)
    r = f.add_run("读懂卷面  ·  找准错因  ·  当堂订正  ·  独立过关")
    set_run_font(r, size=7, color="7A888E")
    r = f.add_run("\t第 ")
    set_run_font(r, size=7.5, color="7A888E")
    add_field(f, "PAGE")
    r = f.add_run(" 页 / 共 ")
    set_run_font(r, size=7.5, color="7A888E")
    add_field(f, "NUMPAGES")
    r = f.add_run(" 页")
    set_run_font(r, size=7.5, color="7A888E")
    p_border(f, "top", "D9E2E5", 4, 3)


def render_cover(doc, d):
    th = d["theme"]; c = d["cover"]
    t = new_table(doc, 1, 1, [17.8])
    no_split(t.rows[0])
    cell = t.cell(0, 0)
    cell_bg(cell, th["primary"])
    cell_margins(cell, top=530, start=430, bottom=400, end=430)
    p = cell.paragraphs[0]
    fmt_p(p, after=17, line=1)
    r = p.add_run("WEEKEND STUDY GUIDE   /   " + c.get("issue", "2026 · 12 / 25"))
    set_run_font(r, size=7.8, color=th["light"], bold=True)
    p = cell.add_paragraph(); fmt_p(p, after=3, line=1.02)
    r = p.add_run(c.get("title", "周末辅导教材")); set_run_font(r, size=31, color="FFFFFF", bold=True)
    p = cell.add_paragraph(); fmt_p(p, after=12, line=1.05)
    r = p.add_run(c.get("grade_subject", "")); set_run_font(r, size=19.5, color="FFFFFF", bold=True)
    p = cell.add_paragraph(); fmt_p(p, after=7, line=1.3)
    r = p.add_run(c.get("tagline", "")); set_run_font(r, size=13, color=th["accent_light"], bold=True)
    p = cell.add_paragraph(); fmt_p(p, after=22, line=1.5)
    r = p.add_run(c.get("blurb", "")); set_run_font(r, size=9, color=th["light"])
    p = cell.add_paragraph(); fmt_p(p, after=0, line=1)
    r = p.add_run("读懂卷面  ·  找准错因  ·  当堂订正  ·  独立过关")
    set_run_font(r, size=8.1, color=th["accent_light"])
    spacer(doc, 5)

    stats = c.get("stats", [])
    if stats:
        t = new_table(doc, 1, len(stats), [17.8 / len(stats)] * len(stats), border="FFFFFF", bsize=20)
        no_split(t.rows[0])
        for i, (num, label) in enumerate(stats):
            ce = t.cell(0, i)
            cell_bg(ce, th["light"] if i % 2 == 0 else th["tint"])
            cell_margins(ce, top=125, start=160, bottom=100, end=90)
            p = ce.paragraphs[0]; fmt_p(p, after=0, line=1)
            r = p.add_run(num); set_run_font(r, size=15.5, color=th["accent"], bold=True)
            p = ce.add_paragraph(); fmt_p(p, after=0, line=1.1)
            r = p.add_run(label); set_run_font(r, size=7, color="52636A")
    spacer(doc, 6)

    p = doc.add_paragraph(); fmt_p(p, before=4, after=4, line=1.1, keep_next=True)
    r = p.add_run("本 周 学 习 路 线"); set_run_font(r, size=10, color=th["primary"], bold=True)
    route = c.get("route", [])
    if route:
        t = new_table(doc, 1, len(route), [17.8 / len(route)] * len(route), border="FFFFFF", bsize=16)
        no_split(t.rows[0])
        for i, (num, title, text) in enumerate(route):
            ce = t.cell(0, i)
            cell_bg(ce, th["light"])
            cell_margins(ce, top=120, start=150, bottom=110, end=130)
            p = ce.paragraphs[0]; fmt_p(p, after=1, line=1)
            r = p.add_run(num); set_run_font(r, size=8.5, color=th["accent"], bold=True)
            p = ce.add_paragraph(); fmt_p(p, after=2, line=1.12)
            r = p.add_run(title); set_run_font(r, size=9.3, color=th["primary"], bold=True)
            p = ce.add_paragraph(); fmt_p(p, after=0, line=1.25)
            r = p.add_run(text); set_run_font(r, size=7.6, color="4B5D64")
    spacer(doc, 5)

    t = new_table(doc, 1, 1, [17.8])
    ce = t.cell(0, 0)
    cell_bg(ce, th["tint"])
    cell_margins(ce, top=125, start=180, bottom=125, end=180)
    cell_border(ce, left={"val": "single", "sz": 24, "color": th["accent"].replace("#", "")})
    p = ce.paragraphs[0]; fmt_p(p, after=3, line=1.2)
    r = p.add_run("资料依据"); set_run_font(r, size=8, color=th["accent"], bold=True)
    r = p.add_run("   " + d["source"]); set_run_font(r, size=8, color="42545C")
    p = ce.add_paragraph(); fmt_p(p, after=0, line=1.25)
    r = p.add_run("使用前请先看"); set_run_font(r, size=8, color=th["accent"], bold=True)
    r = p.add_run("   " + d["preflight"]); set_run_font(r, size=8, color="42545C")
    spacer(doc, 6)
    fields = [("学习小主人", "________________________"), ("完成日期", "2026 年 ____ 月 ____ 日"), ("每次学习", "□ 20 分钟　□ 25 分钟　□ 30 分钟"), ("我的自评", "☆　☆　☆　☆　☆")]
    t = new_table(doc, 1, 4, [4.45] * 4, border="FFFFFF", bsize=16)
    no_split(t.rows[0])
    for i, (label, line) in enumerate(fields):
        ce = t.cell(0, i); cell_bg(ce, th["light"] if i % 2 == 0 else th["tint"]); cell_margins(ce, 110, 145, 105, 130)
        p = ce.paragraphs[0]; fmt_p(p, after=3, line=1)
        r = p.add_run(label); set_run_font(r, size=7.6, color=th["accent"], bold=True)
        p = ce.add_paragraph(); fmt_p(p, after=0, line=1.1)
        r = p.add_run(line); set_run_font(r, size=8.2, color="34454C")
    p = doc.add_paragraph(); fmt_p(p, before=3, after=0, line=1.3)
    r = p.add_run("学习约定｜先独立做，再对答案；每道错题隔天重做一次，能讲给自己听才算过关。")
    set_run_font(r, size=7.7, color="687980")
    return t


def section_header(doc, d, no, title, subtitle="", page_break=False):
    th = d["theme"]
    if page_break:
        doc.add_page_break()
    p = doc.add_paragraph(); fmt_p(p, before=2, after=1, line=1, keep_next=True)
    r = p.add_run(no + "  "); set_run_font(r, size=21, color=th["accent"], bold=True)
    r = p.add_run(title); set_run_font(r, size=17, color=th["primary"], bold=True)
    if subtitle:
        p = doc.add_paragraph(); fmt_p(p, before=2, after=6, line=1.25, keep_next=True)
        r = p.add_run(subtitle); set_run_font(r, size=9.5, color=th["accent"], bold=True)
    p = doc.add_paragraph(); fmt_p(p, before=0, after=8, line=1)
    p_border(p, "bottom", th["primary"], 10, 2)
    p.paragraph_format.space_after = Pt(8)


def small_heading(doc, d, text, before=7, after=4):
    th = d["theme"]
    p = doc.add_paragraph(); fmt_p(p, before=before, after=after, line=1.15, keep_next=True)
    r = p.add_run(text); set_run_font(r, size=11, color=th["primary"], bold=True)


def callout(doc, d, title, paras, kind="light", title_color=None):
    th = d["theme"]
    fill = th[kind] if kind in th else kind
    t = new_table(doc, 1, 1, [17.8])
    ce = t.cell(0, 0)
    cell_bg(ce, fill)
    cell_margins(ce, top=155, start=205, bottom=155, end=205)
    cell_border(ce, left={"val": "single", "sz": 24, "color": th["accent"].replace("#", "")})
    first = True
    if title:
        p = ce.paragraphs[0]; first = False
        fmt_p(p, after=3, line=1.2)
        r = p.add_run(title); set_run_font(r, size=9.1, color=title_color or th["accent"], bold=True)
    for txt in paras:
        p = ce.paragraphs[0] if first else ce.add_paragraph()
        first = False
        fmt_p(p, after=3 if txt != paras[-1] else 0, line=1.35)
        add_rich(p, txt, size=9.0, color="34454C")
    spacer(doc, 4)
    return t


def render_table(doc, d, headers, rows, widths=None, first_bold=True, font=8.25, header_bg=None, align_center_cols=()):
    th = d["theme"]
    n = len(headers)
    widths = widths or [17.8 / n] * n
    t = new_table(doc, len(rows) + 1, n, widths, border=th["line"], bsize=4)
    hr = t.rows[0]; no_split(hr); repeat_header(hr)
    for i, h in enumerate(headers):
        ce = hr.cells[i]; cell_bg(ce, header_bg or th["primary"]); cell_margins(ce, 90, 115, 90, 115)
        ce.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        p = ce.paragraphs[0]; fmt_p(p, after=0, line=1.15)
        if i in align_center_cols: p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(str(h)); set_run_font(r, size=font - .1, color="FFFFFF", bold=True)
    for ri, row in enumerate(rows):
        tr = t.rows[ri + 1]; no_split(tr)
        for ci, val in enumerate(row):
            ce = tr.cells[ci]
            cell_bg(ce, th["light"] if ri % 2 == 0 else "FFFFFF")
            cell_margins(ce, 85, 115, 85, 115)
            ce.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            p = ce.paragraphs[0]; fmt_p(p, after=0, line=1.3)
            if ci in align_center_cols: p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            add_rich(p, val, size=font, color=(th["primary"] if (ci == 0 and first_bold) else "34454C"),
                     bold=(ci == 0 and first_bold), accent=th["accent"])
    spacer(doc, 4)
    return t


def render_overview(doc, d):
    th = d["theme"]; o = d["overview"]
    section_header(doc, d, "01", "本周学习概况与薄弱知识点回顾", o.get("subtitle", ""))
    callout(doc, d, "写在开始前", o.get("letter", []), kind="light")
    small_heading(doc, d, "1.1  先看见这些闪光点", 3, 4)
    cards = o.get("strengths", [])
    if cards:
        rows = (len(cards) + 1) // 2
        t = new_table(doc, rows, 2, [8.9, 8.9], border="FFFFFF", bsize=16)
        for i in range(rows * 2):
            ri, ci = divmod(i, 2)
            ce = t.cell(ri, ci)
            if i < len(cards):
                title, text = cards[i]
                cell_bg(ce, th["light"] if i % 2 == 0 else th["tint"])
                cell_margins(ce, 125, 170, 125, 170)
                p = ce.paragraphs[0]; fmt_p(p, after=2, line=1.15)
                r = p.add_run(f"✓  {title}"); set_run_font(r, size=9.3, color=th["primary"], bold=True)
                p = ce.add_paragraph(); fmt_p(p, after=0, line=1.35)
                add_rich(p, text, size=8.55, color="405159")
            else:
                cell_bg(ce, "FFFFFF")
            no_split(t.rows[ri])
        spacer(doc, 5)
    if o.get("coverage"):
        small_heading(doc, d, "1.2  本周作业全景：每张照片都用到", 5, 4)
        render_table(doc, d, ["照片 / 页码", "主要练习内容", "本册对应"], o["coverage"],
                     widths=[5.5, 7.3, 5.0], font=8.2)
    radar_no = "1.3" if o.get("coverage") else "1.2"
    goals_no = "1.4" if o.get("coverage") else "1.3"
    refl_no = "1.5" if o.get("coverage") else "1.4"
    doc.add_page_break()
    small_heading(doc, d, f"{radar_no}  本周薄弱点小雷达", 0, 4)
    if o.get("radar_note"):
        p = doc.add_paragraph(); fmt_p(p, after=5, line=1.35)
        add_rich(p, o["radar_note"], size=8.6, color="4B5C63")
    render_table(doc, d, ["薄弱点", "卷面小证据", "这次卡在哪里", "本周通关动作"],
                 o.get("radar", []), widths=[3.0, 5.45, 5.25, 4.1], font=8.2)
    if o.get("criteria"):
        p = doc.add_paragraph(); fmt_p(p, after=5, line=1.35)
        add_rich(p, "判定口径｜" + o["criteria"], size=8.1, color="5A6A71")
    small_heading(doc, d, f"{goals_no}  经过这一次，我要做到", 5, 4)
    t = new_table(doc, 1, 1, [17.8])
    ce = t.cell(0, 0); cell_bg(ce, th["tint"]); cell_margins(ce, 150, 210, 130, 210)
    cell_border(ce, left={"val": "single", "sz": 24, "color": th["accent"].replace("#", "")})
    first = True
    for goal in o.get("goals", []):
        p = ce.paragraphs[0] if first else ce.add_paragraph(); first = False
        fmt_p(p, after=4, line=1.35)
        r = p.add_run("□  "); set_run_font(r, size=10, color=th["accent"], bold=True)
        add_rich(p, goal, size=8.9, color="35464D")
    spacer(doc, 5)
    small_heading(doc, d, f"{refl_no}  我的周末学习契约", 4, 4)
    prompts = o.get("reflection", ["这一周，我最有把握的一个方法是：", "下一次遇到同类题，我先检查："])
    t = new_table(doc, 1, 2, [8.9, 8.9], border="FFFFFF", bsize=16)
    no_split(t.rows[0])
    for i, prompt in enumerate(prompts[:2]):
        ce = t.cell(0, i); cell_bg(ce, th["light"] if i == 0 else th["tint"]); cell_margins(ce, 130, 175, 120, 175)
        p = ce.paragraphs[0]; fmt_p(p, after=8, line=1.25)
        r = p.add_run(prompt); set_run_font(r, size=8.5, color=th["primary"], bold=True)
        for _ in range(3):
            ln = ce.add_paragraph(); fmt_p(ln, before=3, after=6, line=1.3)
            p_border(ln, "bottom", th["line"], 5, 1)
    spacer(doc, 3)


def render_error(doc, d, e, idx):
    th = d["theme"]
    t = new_table(doc, 1, 2, [2.35, 15.45], border="FFFFFF", bsize=20)
    row = t.rows[0]; no_split(row)
    lc, rc = row.cells
    cell_bg(lc, th["primary"]); cell_bg(rc, th["light"])
    cell_margins(lc, top=185, start=140, bottom=150, end=95)
    cell_margins(rc, top=170, start=230, bottom=160, end=230)
    lc.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
    p = lc.paragraphs[0]; fmt_p(p, after=1, line=1)
    r = p.add_run("错 题 精 讲"); set_run_font(r, size=7.2, color=th["accent_light"], bold=True)
    p = lc.add_paragraph(); fmt_p(p, after=4, line=1)
    r = p.add_run(e["no"]); set_run_font(r, size=28, color="FFFFFF", bold=True)
    p = lc.add_paragraph(); fmt_p(p, after=0, line=1.35)
    r = p.add_run(e.get("label", "")); set_run_font(r, size=7.1, color=th["light"])

    p = rc.paragraphs[0]; fmt_p(p, after=2, line=1.25)
    r = p.add_run(e["title"]); set_run_font(r, size=12.2, color=th["primary"], bold=True)
    p = rc.add_paragraph(); fmt_p(p, after=5, line=1.25)
    r = p.add_run(e.get("tag", "")); set_run_font(r, size=8.0, color=th["accent"], bold=True)

    def block(label, text, tone="normal"):
        p = rc.add_paragraph()
        fmt_p(p, before=2, after=2 if tone != "answer" else 0, line=1.36,
              keep_next=False)
        if tone == "answer":
            p_bg(p, "FFFFFF")
            p_border(p, "left", th["accent"], 18, 7)
            p.paragraph_format.left_indent = Cm(0.18)
            p.paragraph_format.space_before = Pt(4); p.paragraph_format.space_after = Pt(4)
        r = p.add_run(label + "  "); set_run_font(r, size=8.25, color=(th["primary"] if tone == "answer" else th["accent"]), bold=True)
        if isinstance(text, (list, tuple)):
            for i, s in enumerate(text):
                if i:
                    p.add_run("\n")
                add_rich(p, s, size=8.95, color="2D3D44")
        else:
            add_rich(p, text, size=8.95, color="2D3D44")

    block("原题回放", e["original"])
    block("我的卷面", e["mine"])
    block("错因诊断", e["diagnosis"])
    block("正确思路", e["steps"])
    block("正确答案", e["answer"], tone="answer")
    if e.get("check"):
        block(e.get("check_label", "检验与迁移"), e["check"])
    spacer(doc, 7)


def render_modules(doc, d):
    th = d["theme"]
    section_header(doc, d, "03", "知识点梳理与针对性例题", d.get("modules_intro", ""), page_break=True)
    for i, m in enumerate(d["modules"], 1):
        t = new_table(doc, 1, 2, [1.18, 16.62], border="FFFFFF", bsize=18)
        no_split(t.rows[0])
        lc, rc = t.cell(0, 0), t.cell(0, 1)
        cell_bg(lc, th["accent"]); cell_bg(rc, th["light"])
        cell_margins(lc, top=130, start=50, bottom=120, end=50)
        cell_margins(rc, top=120, start=185, bottom=110, end=185)
        lc.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        p = lc.paragraphs[0]; fmt_p(p, after=0, line=1); p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(f"{i:02d}"); set_run_font(r, size=15, color="FFFFFF", bold=True)
        p = rc.paragraphs[0]; fmt_p(p, after=0, line=1.22)
        r = p.add_run(m["title"]); set_run_font(r, size=12, color=th["primary"], bold=True)
        if m.get("idea"):
            p = rc.add_paragraph(); fmt_p(p, after=0, line=1.32)
            add_rich(p, m["idea"], size=8.6, color="42545C")
        spacer(doc, 4)
        for b in m.get("bullets", []):
            p = doc.add_paragraph(); fmt_p(p, after=3.5, line=1.4, left=0.38, hanging=0.32)
            r = p.add_run("◆  "); set_run_font(r, size=7.6, color=th["accent"], bold=True)
            add_rich(p, b, size=9.2, color="2E3F46")
        if m.get("table"):
            tb = m["table"]
            render_table(doc, d, tb["headers"], tb["rows"], widths=tb.get("widths"), font=tb.get("font", 8.35))
        for ex in m.get("examples", []):
            t = new_table(doc, 1, 1, [17.8])
            ce = t.cell(0, 0)
            cell_bg(ce, th["tint"]); cell_margins(ce, 135, 190, 135, 190)
            cell_border(ce, left={"val": "single", "sz": 24, "color": th["primary"].replace("#", "")})
            p = ce.paragraphs[0]; fmt_p(p, after=3, line=1.25)
            r = p.add_run(ex["title"]); set_run_font(r, size=9.4, color=th["accent"], bold=True)
            p = ce.add_paragraph(); fmt_p(p, after=3, line=1.4)
            add_rich(p, "例题  " + ex["q"], size=9.0, color="2E3F46")
            if ex.get("hint"):
                p = ce.add_paragraph(); fmt_p(p, after=3, line=1.4)
                add_rich(p, "想一想  " + ex["hint"], size=8.7, color="4B5C63")
            p = ce.add_paragraph(); fmt_p(p, after=0, line=1.4)
            r = p.add_run("解答  "); set_run_font(r, size=8.7, color=th["primary"], bold=True)
            add_rich(p, ex["a"], size=8.85, color="2E3F46")
            spacer(doc, 4)
        spacer(doc, 7)


def render_practice(doc, d):
    th = d["theme"]; pr = d["practice"]
    doc.add_page_break()
    # banner
    t = new_table(doc, 1, 1, [17.8]); no_split(t.rows[0])
    ce = t.cell(0, 0); cell_bg(ce, th["primary"]); cell_margins(ce, 230, 270, 220, 270)
    p = ce.paragraphs[0]; fmt_p(p, after=3, line=1)
    r = p.add_run("PRINTABLE PRACTICE   /   可单独打印"); set_run_font(r, size=7.6, color=th["accent_light"], bold=True)
    p = ce.add_paragraph(); fmt_p(p, after=3, line=1.05)
    r = p.add_run("04  分层练习 · 独立闯关"); set_run_font(r, size=21, color="FFFFFF", bold=True)
    p = ce.add_paragraph(); fmt_p(p, after=0, line=1.3)
    r = p.add_run(pr.get("subtitle", "")); set_run_font(r, size=9.2, color=th["light"])
    spacer(doc, 5)
    if pr.get("note"):
        callout(doc, d, "使用说明", pr["note"] if isinstance(pr["note"], list) else [pr["note"]], kind="tint")
    for ti, tier in enumerate(pr.get("tiers", [])):
        t = new_table(doc, 1, 2, [12.75, 5.05], border="FFFFFF", bsize=10)
        no_split(t.rows[0])
        lc, rc = t.cell(0, 0), t.cell(0, 1)
        cell_bg(lc, th["accent"] if ti % 2 == 0 else th["primary"])
        cell_bg(rc, th["accent"] if ti % 2 == 0 else th["primary"])
        cell_margins(lc, 120, 190, 110, 80); cell_margins(rc, 120, 60, 110, 180)
        p = lc.paragraphs[0]; fmt_p(p, after=0, line=1.18)
        r = p.add_run(tier["title"]); set_run_font(r, size=12.5, color="FFFFFF", bold=True)
        p = rc.paragraphs[0]; fmt_p(p, after=0, line=1.2); p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        r = p.add_run(tier.get("meta", "")); set_run_font(r, size=8.1, color="FFFFFF", bold=True)
        spacer(doc, 4)
        if tier.get("hint"):
            p = doc.add_paragraph(); fmt_p(p, after=5, line=1.35, left=0.12)
            r = p.add_run("▸ "); set_run_font(r, size=8.8, color=th["accent"], bold=True)
            add_rich(p, tier["hint"], size=8.6, color="52636A")
        for sec in tier.get("sections", []):
            p = doc.add_paragraph(); fmt_p(p, before=5, after=4, line=1.2, keep_next=True)
            r = p.add_run(sec["heading"]); set_run_font(r, size=10.2, color=th["primary"], bold=True)
            items = sec["items"]
            for j, item in enumerate(items):
                if isinstance(item, str):
                    item = {"q": item, "lines": 0}
                p = doc.add_paragraph(); fmt_p(p, after=3, line=1.45, left=0.25, hanging=0.25, keep_next=item.get("lines", 0) > 0)
                add_rich(p, item["q"], size=9.3, color="26363D")
                for _ in range(item.get("lines", 0)):
                    ln = doc.add_paragraph(); fmt_p(ln, before=1, after=3, line=1.25, left=0.25)
                    ln.paragraph_format.keep_with_next = False
                    p_border(ln, "bottom", th["line"], 5, 1)
            spacer(doc, 3)
        spacer(doc, 5)
    if pr.get("workspace"):
        p = doc.add_paragraph(); fmt_p(p, before=4, after=5, line=1.2, keep_next=True)
        r = p.add_run("草稿、画图与验算区"); set_run_font(r, size=11, color=th["primary"], bold=True)
        t = new_table(doc, 1, 2, [8.9, 8.9], border="FFFFFF", bsize=16)
        no_split(t.rows[0])
        for i, title in enumerate(["画一画 / 列一列", "验一验 / 讲一讲"]):
            ce = t.cell(0, i); cell_bg(ce, th["light"] if i == 0 else th["tint"]); cell_margins(ce, 115, 175, 115, 175)
            p = ce.paragraphs[0]; fmt_p(p, after=15, line=1.15)
            r = p.add_run(title); set_run_font(r, size=8.5, color=th["accent"], bold=True)
            for _ in range(11):
                ln = ce.add_paragraph(); fmt_p(ln, before=1, after=5, line=1.3)
                p_border(ln, "bottom", th["line"], 5, 1)
        spacer(doc, 6)


def render_answers(doc, d):
    th = d["theme"]
    doc.add_page_break()
    section_header(doc, d, "附", "分层练习参考答案与思路提示", "先独立完成，再对照订正；开放题鼓励有不同的合理表达。")
    callout(doc, d, "使用答案的三个提醒",
            d.get("answers_note", ["先看结果是否正确，再追问“这一步求什么”。", "错题只标错因类别，不整页抄写。", "隔天遮住答案，重做同一题。"]), kind="light")
    for tier in d.get("answers", []):
        p = doc.add_paragraph(); fmt_p(p, before=4, after=2, line=1.15, keep_next=True)
        r = p.add_run(tier["title"]); set_run_font(r, size=10.6, color=th["primary"], bold=True)
        p_border(p, "bottom", th["accent"], 8, 1.5)
        for i, ans in enumerate(tier.get("items", []), 1):
            p = doc.add_paragraph(); fmt_p(p, after=2.4, line=1.32, left=0.78, hanging=0.62)
            r = p.add_run(f"{i}."); set_run_font(r, size=8.2, color=th["accent"], bold=True)
            p.paragraph_format.tab_stops.add_tab_stop(Cm(0.78))
            r = p.add_run("\t"); set_run_font(r, size=8.2)
            if isinstance(ans, dict):
                r = p.add_run(ans.get("label", "") + "  "); set_run_font(r, size=8.2, color=th["primary"], bold=True)
                add_rich(p, ans["text"], size=8.45, color="34454C")
            else:
                add_rich(p, ans, size=8.45, color="34454C")
        spacer(doc, 3)


def render_study(doc, d):
    th = d["theme"]; s = d["study"]
    doc.add_page_break()
    section_header(doc, d, "05", "学习建议与可选教学视频链接", s.get("subtitle", ""))
    callout(doc, d, "先定一个小目标", s.get("intro", []), kind="tint")
    if s.get("rounds"):
        small_heading(doc, d, "5.1  三段复习：把一次订正变成一周记忆", 4, 4)
        render_table(doc, d, s.get("round_headers", ["轮次", "具体任务", "时长", "完成"]),
                     s["rounds"], widths=[2.0, 10.25, 2.3, 3.25], font=8.45, align_center_cols=(2, 3))
    if s.get("habits"):
        small_heading(doc, d, "5.2  本周要带走的几个好习惯", 5, 4)
        for title, text in s["habits"]:
            p = doc.add_paragraph(); fmt_p(p, after=4, line=1.4, left=0.3, hanging=0.3)
            r = p.add_run("◆  "); set_run_font(r, size=7.5, color=th["accent"], bold=True)
            r = p.add_run(title + "｜"); set_run_font(r, size=9.1, color=th["primary"], bold=True)
            add_rich(p, text, size=9.0, color="34454C")
    if s.get("media"):
        small_heading(doc, d, "5.3  关于教学视频与音频资源", 6, 4)
        callout(doc, d, s.get("media_title", "本次不附外部链接"), s["media"], kind="light")
    if s.get("challenge"):
        small_heading(doc, d, "5.4  周末微项目（选做）", 6, 4)
        callout(doc, d, s["challenge"][0], s["challenge"][1:], kind="tint")


def render_parent(doc, d):
    th = d["theme"]; pa = d["parent"]
    doc.add_page_break()
    section_header(doc, d, "06", "给家长的使用说明", pa.get("subtitle", ""))
    callout(doc, d, "先看使用顺序", pa.get("intro", []), kind="light")
    if pa.get("plan"):
        small_heading(doc, d, "6.1  这份教材怎么用", 3, 4)
        t = new_table(doc, 1, len(pa["plan"]), [17.8 / len(pa["plan"])] * len(pa["plan"]), border="FFFFFF", bsize=16)
        no_split(t.rows[0])
        for i, (title, mins, text) in enumerate(pa["plan"]):
            ce = t.cell(0, i); cell_bg(ce, th["light"] if i % 2 == 0 else th["tint"])
            cell_margins(ce, 135, 170, 130, 170)
            p = ce.paragraphs[0]; fmt_p(p, after=2, line=1.18)
            r = p.add_run(title); set_run_font(r, size=9.8, color=th["primary"], bold=True)
            r = p.add_run("  " + mins); set_run_font(r, size=8, color=th["accent"], bold=True)
            p = ce.add_paragraph(); fmt_p(p, after=0, line=1.38)
            add_rich(p, text, size=8.55, color="405159")
        spacer(doc, 6)
    if pa.get("check"):
        small_heading(doc, d, "6.2  检查时看什么", 4, 4)
        for txt in pa["check"]:
            p = doc.add_paragraph(); fmt_p(p, after=4, line=1.4, left=0.45, hanging=0.4)
            r = p.add_run("□  "); set_run_font(r, size=9.5, color=th["accent"], bold=True)
            add_rich(p, txt, size=9.0, color="34454C")
    if pa.get("week"):
        small_heading(doc, d, "6.3  一周复习节奏", 6, 4)
        render_table(doc, d, ["时间", "家长陪做的 10 分钟"], pa["week"], widths=[2.7, 15.1], font=8.65)
    if pa.get("quote"):
        small_heading(doc, d, "6.4  给家长的一句话", 5, 4)
        callout(doc, d, pa["quote"][0], pa["quote"][1:], kind="tint")
    # "今晚就能做" tips are kept in the data for future editions; the print layout
    # ends with the one-sentence quote so the parent section stays tight and balanced.


def render_closing(doc, d):
    if not d.get("closing"):
        return
    th = d["theme"]
    spacer(doc, 8)
    t = new_table(doc, 1, 1, [17.8]); no_split(t.rows[0])
    ce = t.cell(0, 0); cell_bg(ce, th["primary"]); cell_margins(ce, 190, 240, 190, 240)
    p = ce.paragraphs[0]; fmt_p(p, after=0, line=1.45)
    add_rich(p, d["closing"], size=11.5, color="FFFFFF", bold=True, accent=th["accent_light"])


def render(doc_data, out_path: Path):
    d = doc_data
    summary = Document()
    setup_page(summary, d)
    render_cover(summary, d)
    summary.add_page_break()
    if d.get("overview"):
        render_overview(summary, d)
    if d.get("errors"):
        section_header(summary, d, "02", d.get("errors_title", "错题精讲：把卡住的一步讲透"), d.get("errors_intro", ""), page_break=True)
        for i, e in enumerate(d["errors"], 1):
            render_error(summary, d, e, i)
    if d.get("modules"):
        render_modules(summary, d)
    if d.get("practice"):
        render_practice(summary, d)
    if d.get("study"):
        render_study(summary, d)
    if d.get("parent"):
        render_parent(summary, d)
    if d.get("answers"):
        render_answers(summary, d)
    # The closing motto is intentionally kept on the cover; avoid an orphan final page.
    out_path.parent.mkdir(parents=True, exist_ok=True)
    summary.core_properties.title = f"{d['grade']}{d['subject']}周末辅导教材"
    summary.core_properties.subject = "周末个性化学习手册"
    summary.core_properties.author = "拾光学习室"
    summary.save(out_path)
