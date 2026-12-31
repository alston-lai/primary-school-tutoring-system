"""Print-ready HTML companion for the DOCX premium layout (deterministic, no model calls)."""
import html
import re

from .premium_builder import number_steps, section_numbers


def rich(text):
    s = html.escape(str(text))
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    return s.replace("\n", "<br>")


def table(headers, rows, widths=None, cls=""):
    cols = ""
    if widths:
        cols = "<colgroup>" + "".join(f'<col style="width:{w/17.8*100:.2f}%">' for w in widths) + "</colgroup>"
    out = [f'<table class="grid {cls}">{cols}<thead><tr>' + "".join(f"<th>{rich(h)}</th>" for h in headers) + "</tr></thead><tbody>"]
    for row in rows:
        out.append("<tr>" + "".join(f"<td>{rich(x)}</td>" for x in row) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def section_header(no, title, sub=""):
    return f'<header class="section-head"><div><span class="secno">{rich(no)}</span><h1>{rich(title)}</h1></div><p>{rich(sub)}</p><div class="rule"></div></header>'


def callout(title, paras, cls=""):
    return f'<aside class="callout {cls}"><h4>{rich(title)}</h4>' + "".join(f"<p>{rich(x)}</p>" for x in paras) + "</aside>"


def error_card(e):
    steps = e.get("steps", "")
    if isinstance(steps, (list, tuple)):
        steps = "<br>".join(rich(step) for step in number_steps(steps, e.get("original", "")))
    else:
        steps = rich(steps)
    return f'''<article class="error-card">
<div class="error-side"><span>错 题 精 讲</span><b>{rich(e["no"])}</b><small>{rich(e.get("label",""))}</small></div>
<div class="error-main"><h3>{rich(e["title"])}</h3><div class="tag">{rich(e.get("tag",""))}</div>
<p><strong class="lab">照片出处</strong>{rich(e.get("source", ""))}</p>
<p><strong class="lab">原题回放</strong>{rich(e["original"])}</p>
<p><strong class="lab">我的卷面</strong>{rich(e["mine"])}</p>
<p><strong class="lab">错因诊断</strong>{rich(e["diagnosis"])}</p>
<p><strong class="lab">正确思路</strong>{steps}</p>
<p class="answer"><strong class="lab">正确答案</strong>{rich(e["answer"])}</p>
{f'<p><strong class="lab">{rich(e.get("check_label","检验与迁移"))}</strong>{rich(e["check"])}</p>' if e.get("check") else ""}
</div></article>'''


def manual_card(item):
    source = str(item.get("source") or "")
    title = source
    tag = "题目出处已标注｜需人工确认是否属于错题"
    parts = []
    if item.get("context"):
        parts.append(f'<p><strong class="lab">题目材料</strong>{rich(item["context"])}</p>')
    parts.append(f'<p><strong class="lab">原题回放</strong>{rich(item["original"])}</p>')
    if item.get("diagram"):
        parts.append(f'<p><strong class="lab">图示记录</strong>{rich(item["diagram"])}</p>')
    parts.append(f'<p class="answer"><strong class="lab">卷面答案</strong>{rich(item["mine"])}</p>')
    if item.get("steps"):
        parts.append(f'<p><strong class="lab">正确思路</strong>{rich("；".join(item["steps"]))}</p>')
    if item.get("answer"):
        parts.append(f'<p class="answer"><strong class="lab">参考答案</strong>{rich(item["answer"])}</p>')
    return f'''<article class="error-card manual-card">
<div class="error-side"><span>人 工 核 查</span><b>{rich(item["no"])}</b><small>原题·卷面·答案</small></div>
<div class="error-main"><h3>{rich(title)}</h3><div class="tag">{rich(tag)}</div>
{''.join(parts)}
</div></article>'''


def render(d, path):
    th = d["theme"]
    c = d["cover"]; o = d["overview"]
    layout = d.get("layout") or {}
    nums = section_numbers(d)
    css = f'''
:root{{--primary:#{th["primary"]};--accent:#{th["accent"]};--light:#{th["light"]};--tint:#{th["tint"]};--line:#{th["line"]};--accent-light:#{th["accent_light"]};}}
*{{box-sizing:border-box}}
@page{{size:A4;margin:15mm 16mm 17mm 16mm}}
html,body,*{{-webkit-print-color-adjust:exact !important;print-color-adjust:exact !important;color-adjust:exact !important}}
body{{font-family:"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;font-size:9.5pt;line-height:1.62;color:#26363d;margin:0}}
p{{margin:0 0 5pt}}
strong{{color:var(--primary)}}
h1,h2,h3,h4{{margin:0;line-height:1.3}}
.page-start{{break-before:page}}
.stats,.route,.evidence,.profile{{break-inside:avoid}}
.profile{{display:grid;grid-template-columns:repeat(4,1fr);gap:1.6mm;margin-top:5mm}}
.profile div{{background:var(--light);padding:2.7mm 3.2mm;min-height:17mm}}
.profile div:nth-child(even){{background:var(--tint)}}
.profile small{{display:block;font-size:7.5pt;font-weight:700;color:var(--accent);margin-bottom:1.1mm}}
.profile span{{font-size:8.3pt;color:#34454c}}
.cover-note{{font-size:7.8pt;color:#687980;margin-top:2mm}}
.cover{{background-color:var(--primary);color:#fff;padding:17mm 14mm 13mm;border-top:3pt solid var(--accent);margin:0 0 6mm}}
.cover .eyebrow{{font-size:7.8pt;font-weight:700;letter-spacing:.5pt;color:var(--accent-light)}}
.cover h1{{font-size:33pt;font-weight:800;letter-spacing:1pt;margin:7mm 0 3mm}}
.cover .gs{{font-size:20pt;font-weight:700;margin-bottom:5mm}}
.cover .tagline{{font-size:13pt;font-weight:700;color:var(--accent-light);margin-bottom:4mm}}
.cover .blurb{{font-size:9.2pt;color:#e4eeee;line-height:1.8;max-width:148mm}}
.cover .motto{{font-size:8.2pt;color:var(--accent-light);margin-top:8mm}}
.stats{{display:grid;grid-template-columns:repeat({len(c.get("stats",[]))},1fr);gap:1.6mm;margin-bottom:6mm}}
.stat{{padding:3.2mm 3.7mm;background:var(--light)}}
.stat:nth-child(even){{background:var(--tint)}}
.stat b{{font-size:17pt;color:var(--accent);display:block;line-height:1.2}}
.stat span{{font-size:7.4pt;color:#52636a}}
.label-line{{font-weight:700;color:var(--primary);font-size:10.5pt;letter-spacing:1px;margin:4mm 0 2mm}}
.route{{display:grid;grid-template-columns:repeat({len(c.get("route",[]))},1fr);gap:1.6mm;margin-bottom:4mm}}
.stop{{background:var(--light);padding:3mm 3.5mm;break-inside:avoid}}
.stop small{{font-weight:700;color:var(--accent);font-size:8pt}}
.stop h4{{font-size:9.5pt;color:var(--primary);margin:1mm 0}}
.stop p{{font-size:7.7pt;color:#4b5d64;margin:0;line-height:1.55}}
.evidence{{background:var(--tint);border-left:2.5pt solid var(--accent);padding:3.5mm 4.3mm;break-inside:avoid}}
.evidence p{{font-size:8.2pt;margin:0;line-height:1.65}}
.evidence b{{color:var(--accent)}}
.sec-head{{margin:3mm 0 4.5mm;break-after:avoid}}
.sec-head>div{{display:flex;align-items:baseline;gap:3mm}}
.secno{{font-size:23pt;font-weight:800;color:var(--accent);line-height:1}}
.sec-head h1{{font-size:19pt;color:var(--primary);letter-spacing:.4pt}}
.sec-head p{{font-size:9.5pt;font-weight:600;color:var(--accent);margin:1.7mm 0 0}}
.sec-head .rule{{height:1.1pt;background:var(--primary);margin-top:3mm}}
.callout{{background:var(--light);border-left:2.5pt solid var(--accent);padding:3.5mm 4.3mm;margin:2mm 0 4mm;break-inside:avoid}}
.callout.tint{{background:var(--tint);border-left-color:var(--primary)}}
.callout h4{{font-size:9.6pt;color:var(--accent);margin-bottom:1.7mm}}
.callout p{{font-size:9.2pt;margin-bottom:1.5mm;line-height:1.68}}
.callout p:last-child{{margin-bottom:0}}
.mini{{font-size:11.5pt;color:var(--primary);margin:4mm 0 2.3mm;break-after:avoid}}
.grid{{width:100%;border-collapse:collapse;table-layout:fixed;margin:2mm 0 4mm;font-size:8.5pt;line-height:1.55}}
.grid th{{background:var(--primary);color:#fff;text-align:left;padding:1.7mm 2mm;font-weight:700;font-size:8.2pt}}
.grid td{{padding:1.6mm 2mm;border-bottom:.5pt solid var(--line);vertical-align:middle;word-wrap:break-word}}
.grid tbody tr:nth-child(odd){{background:var(--light)}}
.grid td:first-child{{color:var(--primary);font-weight:600}}
.grid tr{{break-inside:avoid}}
.note{{font-size:8.3pt;color:#53646b;margin:0 0 3mm}}
.success-grid{{display:grid;grid-template-columns:1fr 1fr;gap:1.6mm;margin:2mm 0 4mm}}
.success{{padding:3mm 3.7mm;background:var(--light);break-inside:avoid}}
.success:nth-child(even){{background:var(--tint)}}
.success h4{{font-size:9.6pt;color:var(--primary);margin-bottom:1mm}}
.success p{{font-size:8.7pt;margin:0;line-height:1.65;color:#405159}}
.goals{{background:var(--tint);border-left:2.5pt solid var(--accent);padding:3.5mm 4.3mm;margin:2mm 0 5mm}}
.goals p{{font-size:9pt;margin-bottom:1.6mm}}
.goals p:last-child{{margin-bottom:0}}
.error-card{{display:grid;grid-template-columns:23.5mm 1fr;margin:0 0 4.5mm;break-inside:avoid;background:var(--light)}}
.error-side{{background:var(--primary);color:#fff;padding:4.2mm 2.8mm}}
.error-side span{{display:block;color:var(--accent-light);font-size:7pt;font-weight:700;letter-spacing:1px}}
.error-side b{{display:block;font-size:29pt;line-height:1.1;margin:2mm 0}}
.error-side small{{font-size:7pt;line-height:1.55;color:#dce8e8;display:block}}
.error-main{{padding:4mm 4.3mm 3.3mm}}
.error-main h3{{font-size:12.8pt;color:var(--primary);margin-bottom:1mm}}
.error-main .tag{{font-size:8.3pt;color:var(--accent);font-weight:600;margin-bottom:2.5mm}}
.error-main p{{font-size:9.2pt;line-height:1.68;margin:0 0 2mm}}
.error-main .lab{{font-size:8.5pt;color:var(--accent);margin-right:2.2mm}}
.error-main .answer{{background:#fff;border-left:2.3pt solid var(--accent);padding:2.1mm 2.7mm;margin:2.5mm 0}}
.error-main .answer strong{{color:var(--primary)}}
.module-head{{display:grid;grid-template-columns:10.5mm 1fr;margin:5mm 0 2mm;break-after:avoid}}
.module-head .num{{background:var(--accent);color:#fff;font-weight:800;font-size:15pt;display:flex;align-items:center;justify-content:center}}
.module-head .txt{{background:var(--light);padding:2.6mm 3.7mm}}
.module-head h3{{font-size:12.2pt;color:var(--primary);margin-bottom:.7mm}}
.module-head p{{font-size:8.7pt;color:#42545c;margin:0}}
.module-coverage{{font-size:8pt;color:var(--accent);font-weight:700;margin:0 0 2mm 13mm}}
.bullets{{margin:0 0 2.5mm;padding:0;list-style:none}}
.bullets li{{font-size:9.2pt;line-height:1.68;margin-bottom:1.5mm;padding-left:4.5mm;position:relative}}
.bullets li:before{{content:"◆";color:var(--accent);font-size:7pt;position:absolute;left:0;top:.35mm}}
.example{{background:var(--tint);border-left:2.5pt solid var(--primary);padding:3.2mm 3.8mm;margin:2mm 0 3mm;break-inside:avoid}}
.example h4{{font-size:9.5pt;color:var(--accent);margin-bottom:1.3mm}}
.example p{{font-size:9pt;line-height:1.7;margin:0 0 1mm}}
.example b{{color:var(--primary);margin-right:1.8mm}}
.practice-banner{{background:var(--primary);color:#fff;padding:9mm 9mm 8mm;margin:0 0 4mm;break-after:avoid}}
.practice-banner small{{color:var(--accent-light);font-size:7.8pt;font-weight:700;letter-spacing:.6pt}}
.practice-banner h1{{font-size:22pt;margin:1.5mm 0}}
.practice-banner p{{font-size:9.3pt;margin:0;color:var(--light)}}
.tier-head{{display:flex;justify-content:space-between;align-items:center;background:var(--accent);color:#fff;padding:2.8mm 3.7mm;margin:5mm 0 2mm;break-after:avoid}}
.tier-head:nth-of-type(even){{background:var(--primary)}}
.tier-head h3{{font-size:12.3pt}}
.tier-head span{{font-size:8pt;font-weight:600}}
.tier-hint{{font-size:8.7pt;color:#52636a;margin:0 0 2.5mm}}
.sec-title{{font-size:10.4pt;color:var(--primary);margin:3.5mm 0 1.8mm;break-after:avoid}}
.q{{font-size:9.3pt;line-height:1.7;margin:0 0 1.5mm;break-after:avoid}}
.wline{{height:6.3mm;border-bottom:.5pt solid var(--line);margin:0 0 1.1mm}}
.ans-title{{font-size:11pt;color:var(--primary);border-bottom:1pt solid var(--accent);padding-bottom:.7mm;margin:2.5mm 0 1.4mm;break-after:avoid}}
.ans{{font-size:8.55pt;line-height:1.48;margin:0 0 1.05mm;padding-left:6mm;text-indent:-6mm}}
.ans b{{color:var(--accent)}}
.workspace{{display:grid;grid-template-columns:1fr 1fr;gap:1.6mm;margin:2mm 0 3mm;break-inside:avoid}}
.workspace div{{background:var(--light);padding:3mm 3.8mm}}
.workspace div:nth-child(even){{background:var(--tint)}}
.workspace h4{{font-size:8.7pt;color:var(--accent);margin-bottom:2mm}}
.workspace i{{display:block;height:8.6mm;border-bottom:.5pt solid var(--line)}}
.reflect{{display:grid;grid-template-columns:1fr 1fr;gap:1.6mm;margin:2mm 4mm 4mm 0;break-inside:avoid}}
.reflect div{{background:var(--light);padding:3mm 3.6mm}}
.reflect div:nth-child(even){{background:var(--tint)}}
.reflect h4{{font-size:8.7pt;color:var(--primary);margin-bottom:2mm}}
.reflect i{{display:block;height:6.3mm;border-bottom:.5pt solid var(--line)}}
.closing{{background:var(--primary);color:#fff !important;padding:5mm 6mm;margin-top:7mm;font-size:12pt;font-weight:700;line-height:1.7;break-inside:avoid}}
.closing strong{{color:var(--accent-light)}}
.small-note{{font-size:7.8pt;color:#6a7a80}}
'''
    h = [f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{rich(d["grade"])}{rich(d["subject"])} · {rich(layout.get("html_title", "周末辅导教材"))}</title><style>{css}</style></head><body>']
    # cover
    cover_eyebrow = layout.get("cover_eyebrow", "WEEKEND STUDY GUIDE")
    cover_motto = layout.get("cover_motto", "读懂卷面 · 找准错因 · 当堂订正 · 独立过关")
    h.append(f'<div class="cover"><div class="eyebrow">{rich(cover_eyebrow)}&nbsp; / &nbsp;{rich(c.get("issue","2026 · 12 / 25"))}</div>')
    h.append(f'<h1>{rich(c.get("title","周末辅导教材"))}</h1><div class="gs">{rich(c.get("grade_subject",""))}</div><div class="tagline">{rich(c.get("tagline",""))}</div><div class="blurb">{rich(c.get("blurb",""))}</div><div class="motto">{rich(cover_motto)}</div></div>')
    if c.get("stats"):
        h.append('<div class="stats">' + "".join(f'<div class="stat"><b>{rich(n)}</b><span>{rich(t)}</span></div>' for n, t in c["stats"]) + '</div>')
    if c.get("route"):
        h.append(f'<div class="label-line">{rich(layout.get("route_title", "本 周 学 习 路 线"))}</div><div class="route">' + "".join(f'<div class="stop"><small>{rich(n)}</small><h4>{rich(t)}</h4><p>{rich(x)}</p></div>' for n, t, x in c["route"]) + '</div>')
    h.append(f'<div class="evidence"><p><b>资料依据</b>　{rich(d["source"])}</p><p><b>使用前请先看</b>　{rich(d["preflight"])}</p></div>')
    h.append('<div class="profile"><div><small>学习小主人</small><span>________________________</span></div><div><small>完成日期</small><span>2026 年 ____ 月 ____ 日</span></div><div><small>每次学习</small><span>□ 20 分钟　□ 25 分钟　□ 30 分钟</span></div><div><small>我的自评</small><span>☆　☆　☆　☆　☆</span></div></div>')
    h.append('<p class="cover-note">学习约定｜先独立做，再对答案；每道错题隔天重做一次，能讲给自己听才算过关。</p>')
    # overview
    h.append('<div class="page-start">' + section_header(nums.get("overview", "01"), layout.get("overview_title", "本周学习概况与薄弱知识点回顾"), o.get("subtitle", "")))
    h.append(callout("写在开始前", o.get("letter", [])))
    h.append(f'<h2 class="mini">1.1　{rich(layout.get("overview_strengths_title", "先看见这些闪光点"))}</h2><div class="success-grid">' + "".join(f'<div class="success"><h4>✓ {rich(t)}</h4><p>{rich(x)}</p></div>' for t, x in o.get("strengths", [])) + '</div>')
    if o.get("coverage"):
        h.append(f'<h2 class="mini">1.2　{rich(layout.get("overview_coverage_title", "本周作业全景：每张照片都用到"))}</h2>')
        coverage_headers = o.get("coverage_headers") or ["照片 / 页码", "主要练习内容", "本册对应"]
        h.append(table(coverage_headers, o["coverage"], [5.5, 7.3, 5.0], "coverage"))
    radar_no, goals_no, refl_no = ("1.3", "1.4", "1.5") if o.get("coverage") else ("1.2", "1.3", "1.4")
    h.append('</div><div class="page-start">')
    h.append(f'<h2 class="mini" style="margin-top:0">{radar_no}　{rich(layout.get("overview_radar_title", "本周薄弱点小雷达"))}</h2>')
    if o.get("radar_note"):
        h.append(f'<p class="note">{rich(o["radar_note"])}</p>')
    h.append(table(["薄弱点", "卷面小证据", "这次卡在哪里", "本周通关动作"], o.get("radar", []), widths=[3.0, 5.45, 5.25, 4.1]))
    if o.get("criteria"):
        h.append(f'<p class="note"><b>判定口径｜</b>{rich(o["criteria"])}</p>')
    for extra in o.get("extra_tables") or []:
        h.append(f'<h2 class="mini">{rich(extra.get("title", ""))}</h2>')
        h.append(table(extra.get("headers", []), extra.get("rows", []), extra.get("widths")))
    if o.get("pending"):
        h.append(f'<h2 class="mini">{rich(o.get("pending_title", "待核对事项"))}</h2>')
        h.append('<ul class="bullets">' + "".join(f"<li>{rich(item)}</li>" for item in o["pending"]) + '</ul>')
    h.append(f'<h2 class="mini">{goals_no}　{rich(layout.get("overview_goals_title", "经过这一次，我要做到"))}</h2><div class="goals">' + "".join(f'<p>□　{rich(x)}</p>' for x in o.get("goals", [])) + '</div>')
    h.append('</div>')
    # errors
    if d.get("errors"):
        h.append('<div class="page-start">' + section_header(nums["errors"], d.get("errors_title", "错题精讲：把卡住的一步讲透"), d.get("errors_intro", "")))
        h.extend(error_card(e) for e in d["errors"])
        h.append('</div>')
    if d.get("manual_review"):
        h.append('<div class="page-start">' + section_header(
            nums["manual_review"], "人工核查题目",
            "以下题目是否属于错题仍需人工确认；保留原题、卷面记录、参考答案和解题思路。",
        ))
        h.extend(manual_card(item) for item in d["manual_review"])
        for image in d.get("manual_review_sources", []):
            h.append('<div class="page-start"><h2 class="mini">人工核查原卷参考</h2>'
                     f'<p>{rich(image["name"])}（保留图形及原始笔迹）</p>'
                     f'<img alt="原卷参考" style="max-width:100%;max-height:230mm" '
                     f'src="{html.escape(image["data_uri"], quote=True)}"></div>')
        h.append('</div>')
    # modules
    if d.get("modules"):
        h.append('<div class="page-start">' + section_header(nums["modules"], "知识点梳理与针对性例题", d.get("modules_intro", "")))
        for i, m in enumerate(d["modules"], 1):
            h.append(f'<div class="module-head"><div class="num">{i:02d}</div><div class="txt"><h3>{rich(m["title"])}</h3><p>{rich(m.get("idea",""))}</p></div></div>')
            if m.get("error_refs"):
                h.append(f'<p class="module-coverage"><b>覆盖错题精讲：</b>{rich("、".join(m["error_refs"]))}</p>')
            if m.get("bullets"):
                h.append('<ul class="bullets">' + "".join(f"<li>{rich(b)}</li>" for b in m["bullets"]) + '</ul>')
            if m.get("table"):
                tb = m["table"]
                h.append(table(tb["headers"], tb["rows"], tb.get("widths")))
            for ex in m.get("examples", []):
                h.append(f'<div class="example"><h4>{rich(ex["title"])}</h4><p><b>例题</b>{rich(ex["q"])}</p>' + (f'<p><b>想一想</b>{rich(ex["hint"])}</p>' if ex.get("hint") else "") + f'<p><b>解答</b>{rich(ex["a"])}</p></div>')
        h.append('</div>')
    # practice
    if d.get("practice"):
        pr = d["practice"]
        practice_eyebrow = layout.get("practice_eyebrow", "PRINTABLE PRACTICE")
        practice_title = layout.get("practice_title", "分层练习 · 独立闯关")
        h.append(f'<div class="page-start"><div class="practice-banner"><small>{rich(practice_eyebrow)}&nbsp; / &nbsp;可单独打印</small><h1>{nums["practice"]}　{rich(practice_title)}</h1><p>' + rich(pr.get("subtitle", "")) + '</p></div>')
        if pr.get("note"):
            h.append(callout("使用说明", pr["note"] if isinstance(pr["note"], list) else [pr["note"]], "tint"))
        for ti, tier in enumerate(pr.get("tiers", [])):
            h.append(f'<div class="tier-head"><h3>{rich(tier["title"])}</h3><span>{rich(tier.get("meta",""))}</span></div>')
            if tier.get("hint"):
                h.append(f'<p class="tier-hint">▸ {rich(tier["hint"])}</p>')
            for sec in tier.get("sections", []):
                h.append(f'<h3 class="sec-title">{rich(sec["heading"])}</h3>')
                for item in sec["items"]:
                    if isinstance(item, str):
                        item = {"q": item, "lines": 0}
                    h.append(f'<p class="q">{rich(item["q"])}</p>' + '<div class="wline"></div>' * item.get("lines", 0))
        if pr.get("workspace"):
            h.append('<h3 class="sec-title" style="margin-top:6mm">草稿、画图与验算区</h3><div class="workspace"><div><h4>画一画 / 列一列</h4>' + '<i></i>'*11 + '</div><div><h4>验一验 / 讲一讲</h4>' + '<i></i>'*11 + '</div></div>')
        h.append('</div>')
    # study
    if d.get("study"):
        s = d["study"]
        study_no = nums["study"]
        h.append('<div class="page-start">' + section_header(study_no, layout.get("study_title", "学习建议与可选教学视频链接"), s.get("subtitle", "")))
        h.append(callout("先定一个小目标", s.get("intro", []), "tint"))
        if s.get("rounds"):
            h.append(f'<h2 class="mini">{int(study_no)}.1　{rich(layout.get("study_rounds_title", "三段复习：把一次订正变成一周记忆"))}</h2>')
            h.append(table(s.get("round_headers", ["轮次", "具体任务", "时长", "完成"]), s["rounds"], [2.0, 10.25, 2.3, 3.25]))
        if s.get("habits"):
            h.append(f'<h2 class="mini">{int(study_no)}.2　{rich(layout.get("study_habits_title", "本周要带走的几个好习惯"))}</h2><ul class="bullets">')
            for title, text in s["habits"]:
                h.append(f'<li><strong>{rich(title)}｜</strong>{rich(text)}</li>')
            h.append('</ul>')
        if s.get("media"):
            h.append(f'<h2 class="mini">{int(study_no)}.3　{rich(layout.get("study_media_title", "关于教学视频与音频资源"))}</h2>' + callout(s.get("media_title", "本次不附外部链接"), s["media"]))
        if s.get("challenge"):
            h.append(f'<h2 class="mini">{int(study_no)}.4　{rich(layout.get("study_challenge_title", "周末微项目（选做）"))}</h2>' + callout(s["challenge"][0], s["challenge"][1:], "tint"))
        h.append('</div>')
    # parent
    if d.get("parent"):
        pa = d["parent"]
        parent_no = nums["parent"]
        h.append('<div class="page-start">' + section_header(parent_no, layout.get("parent_title", "给家长的使用说明"), pa.get("subtitle", "")))
        h.append(callout("先看使用顺序", pa.get("intro", [])))
        if pa.get("plan"):
            h.append(f'<h2 class="mini">{int(parent_no)}.1　{rich(layout.get("parent_plan_title", "这份教材怎么用"))}</h2><div class="success-grid">')
            for title, mins, text in pa["plan"]:
                h.append(f'<div class="success"><h4>{rich(title)} <span class="small-note">{rich(mins)}</span></h4><p>{rich(text)}</p></div>')
            h.append('</div>')
        if pa.get("check"):
            h.append(f'<h2 class="mini">{int(parent_no)}.2　{rich(layout.get("parent_check_title", "检查时看什么"))}</h2><div class="goals">' + "".join(f"<p>□　{rich(x)}</p>" for x in pa["check"]) + '</div>')
        if pa.get("week"):
            h.append(f'<h2 class="mini">{int(parent_no)}.3　{rich(layout.get("parent_week_title", "一周复习节奏"))}</h2>' + table(["时间", "家长陪做的 10 分钟"], pa["week"], [2.7, 15.1]))
        if pa.get("quote"):
            h.append(f'<h2 class="mini">{int(parent_no)}.4　{rich(layout.get("parent_quote_title", "给家长的一句话"))}</h2>' + callout(pa["quote"][0], pa["quote"][1:], "tint"))
        h.append('</div>')
    # answers
    if d.get("answers"):
        h.append('<div class="page-start">' + section_header("附", layout.get("answers_title", "分层练习参考答案与思路提示"), layout.get("answers_subtitle", "先独立完成，再对照订正；开放题鼓励有不同的合理表达。")))
        h.append(callout("使用答案的三个提醒", d.get("answers_note", ["先看结果是否正确，再追问“这一步求什么”。", "错题只标错因类别，不整页抄写。", "隔天遮住答案，重做同一题。"])))
        for tier in d["answers"]:
            h.append(f'<h2 class="ans-title">{rich(tier["title"])}</h2>')
            for i, ans in enumerate(tier.get("items", []), 1):
                if isinstance(ans, dict):
                    h.append(f'<p class="ans"><b>{i:02d}.</b>　<b>{rich(ans.get("label",""))}</b>　{rich(ans["text"])}</p>')
                else:
                    h.append(f'<p class="ans"><b>{i:02d}.</b>　{rich(ans)}</p>')
        h.append('</div>')
    h.append('</body></html>')
    path.write_text("".join(h), encoding="utf-8")
