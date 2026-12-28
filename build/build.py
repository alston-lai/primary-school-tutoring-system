"""Build all guides to DOCX and HTML/PDF."""
import sys, importlib, subprocess, json
from pathlib import Path
from build.harness import ROOT, OUT
from build import render_docx, render_html

NAMES = ["g3_math", "g3_chinese", "g3_english", "g4_math", "g4_chinese", "g4_english"]
TITLES = {"g3_math": "三年级_数学", "g3_chinese": "三年级_语文", "g3_english": "三年级_英语", "g4_math": "四年级_数学", "g4_chinese": "四年级_语文", "g4_english": "四年级_英语"}
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def build(name, pdf=True):
    module = importlib.import_module(f"build.data.{name}")
    d = module.doc
    stem = "周末辅导教材_优化版_" + TITLES[name]
    docx = OUT / (stem + ".docx")
    render_docx.render(d, docx)
    html_path = OUT / "html" / (stem + ".html")
    html_path.parent.mkdir(parents=True, exist_ok=True)
    render_html.render(d, html_path)
    pdf_path = OUT / (stem + ".pdf")
    if pdf:
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-pdf-header-footer",
                        f"--print-to-pdf={pdf_path}", html_path.as_uri()], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
        try:
            import fitz
            doc = fitz.open(pdf_path)
            for i, page in enumerate(doc):
                w, h = page.rect.width, page.rect.height
                page.draw_line((45, h - 31), (w - 45, h - 31), color=(0.82, 0.86, 0.87), width=0.45)
                page.insert_text((46, h - 20), "WEEKEND STUDY GUIDE  /  12·25", fontsize=7, color=(0.42, 0.48, 0.51))
                txt = f"{i+1:02d} / {len(doc):02d}"
                page.insert_text((w - 80, h - 20), txt, fontsize=7, color=(0.42, 0.48, 0.51))
            doc.set_metadata({"title": f"{d['grade']}{d['subject']}周末辅导教材（优化版）", "author": "拾光学习室"})
            doc.saveIncr()
            doc.close()
        except Exception as e:
            print("PDF footer warning:", e)
    return docx, pdf_path


if __name__ == "__main__":
    names = sys.argv[1:] or NAMES
    OUT.mkdir(exist_ok=True)
    for n in names:
        print("building", n, flush=True)
        docx, pdf = build(n)
        print(docx, pdf, flush=True)
