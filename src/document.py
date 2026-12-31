from __future__ import annotations

import shutil
import subprocess
import zipfile
from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from .material import MaterialData
from .logging_module import application_logger
from .pdf_print import render_pdf
from .task_cancellation import TaskCancellation


def _render_docx(
    material: MaterialData, output_path: str | Path,
    *, publish: Callable[[Path, Path], None] | None = None,
    sidecar: bool = True,
) -> Path:
    """Render the final DOCX layout (also reused by the legacy PDF fallback)."""
    output = Path(output_path)
    application_logger.info(
        "辅导材料生成开始：学生=%s，年级=%s，学科=%s",
        material.student,
        material.grade,
        material.subject,
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    if getattr(material, "premium", None):
        from . import premium_docx, premium_html
        with NamedTemporaryFile(dir=output.parent, suffix=".docx", delete=False) as stream:
            staging = Path(stream.name)
        try:
            premium_docx.render(material.premium, staging)
            Document(staging)
            if publish is None:
                staging.replace(output)
            else:
                publish(staging, output)
        finally:
            staging.unlink(missing_ok=True)
        if sidecar:
            # Hidden sidecar lets the legacy PDF service print the same premium layout via Chrome.
            sidecar_path = output.parent / f".premium-{output.stem}.html"
            try:
                premium_html.render(material.premium, sidecar_path)
            except OSError as exc:
                application_logger.warning("优化版 HTML 伴随文件写入失败：%s", str(exc))
        application_logger.info("排版中间文件生成成功：文件=%s", str(output))
        return output

    document = Document()
    section = document.sections[0]
    if material.sources:
        section.page_width = Cm(21)
        section.page_height = Cm(29.7)
    section.top_margin = Pt(36)
    section.bottom_margin = Pt(36)
    section.left_margin = Pt(36)
    section.right_margin = Pt(36)

    title = document.add_heading(material.title, level=0)
    title.alignment = 1
    if material.sources:
        subtitle = document.add_paragraph(f"{material.date_name}  ·  {material.student}")
        subtitle.alignment = 1
    document.add_heading("本周学习概况与薄弱知识点回顾", level=1)
    document.add_paragraph(material.overview)
    if material.strengths:
        document.add_heading("本周做得好的地方", level=2)
        for strength in material.strengths:
            document.add_paragraph(strength, style="List Bullet")
    if material.weak_points:
        document.add_heading("重点薄弱知识点", level=2)
        for point in material.weak_points:
            document.add_paragraph(point, style="List Bullet")
    if material.sources:
        document.add_paragraph("资料来源：" + "、".join(material.sources))

    document.add_heading("错题精讲", level=1)
    if not material.wrong_questions:
        document.add_paragraph("本周没有已核验的确定错题。")
    wrong_questions = material.wrong_questions if material.sources else material.wrong_questions[:5]
    for index, item in enumerate(wrong_questions, 1):
        heading = str(item.get("question_number") or "")
        document.add_heading(f"{index:02}｜{heading}" if material.sources else heading, level=2)
        if item.get("source"):
            document.add_paragraph(str(item["source"]), style="Caption")
        fields = (
            ("原题", item.get("question_text")),
            ("学生原始答案", item.get("student_answer_raw") or "未作答"),
            ("发现的问题", item.get("error_reason") or "待核对"),
            ("正确思路", item.get("solution")),
            ("正确答案", item.get("correct_answer")),
            ("怎样验算", item.get("check")),
            ("卷面订正", item.get("teacher_correction")),
            ("核对提醒", item.get("note")),
        )
        if material.sources:
            table = document.add_table(rows=0, cols=2, style="Light Shading Accent 1")
            table.autofit = False
            label_width = Cm(3.2)
            body_width = section.page_width - section.left_margin - section.right_margin - label_width
            table.columns[0].width = label_width
            table.columns[1].width = body_width
            for label, value in fields:
                if value:
                    cells = table.add_row().cells
                    cells[0].width = label_width
                    cells[1].width = body_width
                    cells[0].paragraphs[0].add_run(label).bold = True
                    cells[1].text = str(value)
        else:
            for label, value in fields:
                if value:
                    document.add_paragraph(f"{label}：{value}")

    if material.manual_review:
        document.add_heading("人工核查题目", level=1)
        document.add_paragraph("这些题目是否属于错题仍需人工确认；同时提供可用的参考答案与正确思路。")
        for item in material.manual_review:
            document.add_heading(f'{item["no"]}｜{item["source"]}', level=2)
            for label, key in (("题目材料", "context"), ("原题", "original"),
                               ("图示记录", "diagram"), ("卷面答案", "mine")):
                if item.get(key):
                    document.add_paragraph(f"{label}：{item[key]}")
        from base64 import b64decode
        from io import BytesIO
        for image in material.manual_review_sources:
            document.add_heading("人工核查原卷参考", level=2)
            document.add_paragraph(image["name"])
            document.add_picture(BytesIO(b64decode(image["data_uri"].split(",", 1)[1])),
                                 width=Cm(image.get("width_cm", 17.8)))
    if material.pending_review:
        document.add_heading("待核对与空白题", level=2)
        document.add_paragraph("以下问题需要结合原卷或清晰照片确认，不计为确错。")
        for item in material.pending_review:
            document.add_paragraph(item, style="List Bullet")

    document.add_heading("知识点梳理与针对性例题", level=1)
    if not material.examples and not material.knowledge_modules:
        document.add_paragraph("本周暂无需要补充的例题。")
    for item in material.examples:
        document.add_paragraph(str(item.get("title") or ""), style="Heading 2")
        document.add_paragraph(str(item.get("prompt") or ""))
        document.add_paragraph("参考答案：" + str(item.get("answer") or ""), style="Quote")
    for index, module in enumerate(material.knowledge_modules, 1):
        document.add_heading(f"知识卡 {index}｜{module['title']}", level=2)
        if module.get("error_refs"):
            document.add_paragraph("覆盖错题精讲：" + "、".join(module["error_refs"]))
        if module["goal"]:
            document.add_paragraph(f"学完要会：{module['goal']}")
        for rule in module["rules"]:
            document.add_paragraph(rule, style="List Bullet")
        for example_number, example in enumerate(module["examples"], 1):
            document.add_heading(f"例题 {index}.{example_number}", level=3)
            document.add_paragraph(example["prompt"])
            document.add_paragraph("想一想：" + example["explanation"])
            document.add_paragraph("答案：" + example["answer"])

    document.add_heading("学习建议与可选教学资料", level=1)
    document.add_paragraph(material.study_suggestion or "先独立完成基础题，再检查薄弱知识点。")
    for index, suggestion in enumerate(material.study_steps, 1):
        document.add_paragraph(f"{index}. {suggestion}")

    document.add_heading("给家长的使用说明", level=1)
    document.add_paragraph(
        material.parent_guidance
        or "建议先让学生独立练习，再与参考答案核对。一次练习建议控制在30至45分钟。"
    )
    for check in material.parent_checklist:
        document.add_paragraph("□ " + check)

    document.add_heading("分层练习", level=1).paragraph_format.page_break_before = True
    if material.sources:
        document.add_paragraph("姓名：_______________　日期：_______________")
        document.add_paragraph("先独立完成。应用题写清每步求什么，并检查单位和答句。")
    levels = (("基础", "基础"), ("巩固", "巩固"), ("挑战", "挑战"))
    for level_key, level_name in levels:
        document.add_heading(level_name, level=2)
        exercises = material.exercises.get(level_key, [])
        if not exercises:
            document.add_paragraph("暂无该难度练习。")
        for index, exercise in enumerate(exercises, 1):
            prompt = document.add_paragraph(f"{index}. {exercise.prompt}")
            prompt.paragraph_format.keep_with_next = True
            for line in range(exercise.work_lines):
                label = "答：" if line == exercise.work_lines - 1 else "　　"
                work = document.add_paragraph(label + "＿＿＿＿＿＿＿＿＿＿＿＿＿＿＿＿＿＿")
                work.paragraph_format.keep_with_next = line < exercise.work_lines - 1

    document.add_heading("参考答案", level=1).paragraph_format.page_break_before = True
    for level_key, level_name in (("基础", "基础"), ("巩固", "巩固"), ("挑战", "挑战")):
        document.add_heading(level_name, level=2)
        exercises = material.exercises.get(level_key, [])
        for index, exercise in enumerate(exercises, 1):
            answer = document.add_paragraph(f"{index}. {exercise.answer}")
            if exercise.explanation:
                answer.paragraph_format.keep_with_next = True
                document.add_paragraph("思路与检验：" + exercise.explanation)

    normal = document.styles["Normal"]
    normal.font.size = Pt(12)
    if material.sources:
        fonts = normal.element.get_or_add_rPr().get_or_add_rFonts()
        fonts.set(qn("w:eastAsia"), "宋体")
    with NamedTemporaryFile(dir=output.parent, suffix=".docx", delete=False) as stream:
        staging = Path(stream.name)
    try:
        document.save(staging)
        Document(staging)
        if publish is None:
            staging.replace(output)
        else:
            publish(staging, output)
    finally:
        staging.unlink(missing_ok=True)
    application_logger.info("排版中间文件生成成功：文件=%s", str(output))
    return output


def generate_docx(
    material: MaterialData,
    output_path: str | Path,
    *,
    publish: Callable[[Path, Path], None] | None = None,
    cancellation: TaskCancellation | None = None,
) -> Path:
    """Generate the final Word (DOCX) deliverable atomically in a private staging dir."""
    output = Path(output_path)
    if output.suffix.lower() != ".docx":
        raise ValueError("DOCX 输出路径必须以 .docx 结尾")
    output.parent.mkdir(parents=True, exist_ok=True)
    application_logger.info(
        "辅导材料 DOCX 生成开始：学生=%s，年级=%s，学科=%s，文件=%s",
        material.student,
        material.grade,
        material.subject,
        output.name,
    )
    with TemporaryDirectory(dir=output.parent, prefix=".docx-work-") as staging_name:
        staging_dir = Path(staging_name)
        staged_docx = staging_dir / output.name
        _render_docx(material, staged_docx, sidecar=False)
        if cancellation is not None:
            cancellation.check()
        Document(staged_docx)
        if not is_docx(staged_docx):
            raise ValueError("未能生成有效的 DOCX 文件")
        if publish is None:
            staged_docx.replace(output)
        else:
            publish(staged_docx, output)
    if not output.is_file() or not is_docx(output):
        raise ValueError("未能生成有效的 DOCX 文件")
    if getattr(material, "premium", None):
        application_logger.info("DOCX生成成功（优化版排版）：文件=%s", str(output))
    else:
        application_logger.info("DOCX生成成功：文件=%s", str(output))
    return output


def convert_html_to_pdf(
    html_path: str | Path,
    pdf_path: str | Path,
    *,
    cancellation: TaskCancellation | None = None,
) -> dict:
    """Print a print-ready HTML file directly to PDF with Chrome (no DOCX involved)."""
    html_file = Path(html_path).resolve()
    pdf = Path(pdf_path).resolve()
    chrome = find_chrome()
    if not chrome:
        return {"success": False, "pdf": None, "reason": "未找到 Chrome 排版引擎"}
    command = [
        chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
        "--no-pdf-header-footer", f"--print-to-pdf={pdf}", html_file.as_uri(),
    ]
    try:
        if cancellation is None:
            result = subprocess.run(command, capture_output=True, timeout=180)
        else:
            result = cancellation.run(command, timeout=180)
    except (OSError, ValueError, ImportError, subprocess.TimeoutExpired) as exc:
        return {"success": False, "pdf": None, "reason": f"Chrome 排版转换失败：{exc}"}
    if result.returncode == 0 and is_pdf(pdf):
        return {"success": True, "pdf": pdf, "reason": None}
    return {"success": False, "pdf": None, "reason": "Chrome 排版转换失败"}


def generate_pdf(
    material: MaterialData,
    output_path: str | Path,
    *,
    publish: Callable[[Path, Path], None] | None = None,
    cancellation: TaskCancellation | None = None,
) -> Path:
    """Generate the final PDF deliverable; no DOCX file is written to the output folder.

    Premium material is printed directly from its HTML layout with Chrome.  Only when
    that engine is unavailable does an internal temporary DOCX fallback run inside a
    private staging directory, which is removed immediately after PDF conversion.
    """
    output = Path(output_path)
    if output.suffix.lower() != ".pdf":
        raise ValueError("PDF 输出路径必须以 .pdf 结尾")
    output.parent.mkdir(parents=True, exist_ok=True)
    application_logger.info(
        "辅导材料 PDF 生成开始：学生=%s，年级=%s，学科=%s，文件=%s",
        material.student,
        material.grade,
        material.subject,
        output.name,
    )
    with TemporaryDirectory(dir=output.parent, prefix=".pdf-work-") as staging_name:
        staging_dir = Path(staging_name)
        staged_pdf = staging_dir / output.name
        published = False
        if getattr(material, "premium", None):
            from . import premium_html
            html_staging = staging_dir / "document.html"
            premium_html.render(material.premium, html_staging)
            if find_chrome():
                conversion = convert_html_to_pdf(html_staging, staged_pdf, cancellation=cancellation)
                if conversion.get("success") and is_pdf(staged_pdf):
                    if publish is None:
                        staged_pdf.replace(output)
                    else:
                        publish(staged_pdf, output)
                    published = True
                    application_logger.info("PDF生成成功（优化版排版）：文件=%s", str(output))
        if not published:
            temp_docx = staging_dir / f"{output.stem}.docx"
            _render_docx(material, temp_docx)
            conversion = convert_docx_to_pdf(temp_docx, staging_dir, cancellation=cancellation)
            converted = Path(conversion["pdf"]) if conversion.get("pdf") else None
            if not conversion.get("success") or converted is None or not is_pdf(converted):
                raise ValueError(conversion.get("reason") or "PDF 生成失败")
            if publish is None:
                converted.replace(output)
            else:
                publish(converted, output)
            published = True
            application_logger.info("PDF生成成功：文件=%s", str(output))
    if not output.is_file() or not is_pdf(output):
        raise ValueError("未能生成有效的 PDF 文件")
    return output


def find_pdf_converter() -> str | None:
    for name in ("libreoffice", "soffice"):
        resolved = shutil.which(name)
        if resolved:
            return resolved
    candidates = (
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    )
    for candidate in candidates:
        if Path(candidate).exists():
            return candidate
    return None


def find_chrome() -> str | None:
    """Browser used only as a deterministic HTML→PDF layout engine (no network)."""
    import os
    env = os.getenv("TUTORING_CHROME")
    candidates = [
        env,
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def is_docx(path: Path) -> bool:
    try:
        if path.stat().st_size <= 1024:
            return False
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if "word/document.xml" not in names:
                return False
            return archive.read("word/document.xml").lstrip().startswith(b"<?xml")
    except (OSError, zipfile.BadZipFile, KeyError):
        return False


def is_pdf(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            if stream.read(5) != b"%PDF-" or stream.seek(0, 2) < 1024:
                return False
            stream.seek(-1024, 2)
            return b"%%EOF" in stream.read()
    except OSError:
        return False


def convert_docx_to_pdf(
    docx_path: str | Path, output_dir: str | Path,
    *, cancellation: TaskCancellation | None = None,
    publish: Callable[[Path, Path], None] | None = None,
) -> dict:
    docx = Path(docx_path).resolve()
    application_logger.info("PDF转换开始：DOCX=%s", str(docx))
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    pdf = output / (docx.stem + ".pdf")
    errors = []
    # Premium documents carry a deterministic HTML sidecar. Print it with Chrome
    # first so the PDF preserves cards, colours, tables and explicit page breaks.
    sidecar = output / f".premium-{docx.stem}.html"
    chrome = find_chrome() if sidecar.is_file() else None
    if chrome and sidecar.is_file():
        try:
            with TemporaryDirectory(dir=output) as staging_dir:
                staged = Path(staging_dir) / pdf.name
                command = [
                    chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
                    "--no-pdf-header-footer", f"--print-to-pdf={staged}", sidecar.resolve().as_uri(),
                ]
                if cancellation is None:
                    result = subprocess.run(command, capture_output=True, timeout=180)
                else:
                    result = cancellation.run(command, timeout=180)
                if result.returncode == 0 and is_pdf(staged):
                    if publish is None:
                        staged.replace(pdf)
                    else:
                        publish(staged, pdf)
                    application_logger.info("PDF转换成功：工具=Chrome优化版排版，文件=%s", str(pdf))
                    return {"success": True, "pdf": pdf, "reason": None}
                errors.append("Chrome优化版排版转换失败")
        except (OSError, ValueError, ImportError, subprocess.TimeoutExpired) as exc:
            errors.append(f"Chrome优化版排版：{exc}")
    for label in ("LibreOffice", "内置 PDF 排版"):
        converter = find_pdf_converter() if label == "LibreOffice" else None
        if label == "LibreOffice" and not converter:
            continue
        try:
            with TemporaryDirectory(dir=output) as staging_dir:
                staging = Path(staging_dir)
                staged = staging / pdf.name
                if converter:
                    command = [
                        converter, f"-env:UserInstallation={(staging / 'office-profile').as_uri()}",
                        "--headless", "--convert-to", "pdf", "--outdir", str(staging), str(docx),
                    ]
                    if cancellation is None:
                        result = subprocess.run(command, capture_output=True, timeout=180)
                    else:
                        result = cancellation.run(command, timeout=180)
                    if result.returncode != 0:
                        errors.append(f"{label} 转换失败")
                        continue
                else:
                    render_pdf(docx, staged, cancellation)
                if not is_pdf(staged):
                    errors.append(f"{label} 未返回完整的 PDF")
                    continue
                if publish is None:
                    staged.replace(pdf)
                else:
                    publish(staged, pdf)
                application_logger.info("PDF转换成功：工具=%s，文件=%s", label, str(pdf))
                return {"success": True, "pdf": pdf, "reason": None}
        except (OSError, ValueError, ImportError, subprocess.TimeoutExpired) as exc:
            errors.append(f"{label}：{exc}")
    reason = "；".join(errors)
    application_logger.error("PDF转换失败：%s", reason)
    return {"success": False, "pdf": None, "reason": reason}
