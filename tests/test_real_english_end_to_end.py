import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from src.db import Database
from src.document import find_pdf_converter, generate_pdf, is_pdf
from src.material import Exercise, MaterialData
from src.tasks import TaskRuntime
from src.workspace import Workspace


class RealEnglishEndToEndTest(unittest.TestCase):
    def test_third_grade_english_folder_end_to_end(self):
        project = Path(__file__).resolve().parent.parent
        source = Path(
            "/Users/alston/Documents/Alston_Docker/小学辅导/"
            "三年级/英语/12 月 25 日"
        )
        workspace = Workspace(source.parent.parent.parent)
        images = workspace.scan_source_folder(source, max_files=20)
        jpgs = [path for path in images if path.suffix.lower() in {".jpg", ".jpeg", ".png"}]
        self.assertEqual(len(jpgs), 4)

        # Read real recognition cache without mutating the production database.
        production_db = Database(project / "data" / "learning.db")
        production_db.initialize()
        cache_rows = []
        connection = production_db.connect()
        try:
            for image in jpgs:
                image_hash = hashlib.sha256(image.read_bytes()).hexdigest()
                row = connection.execute(
                    "SELECT image_hash, recognition_status, parsed_json, "
                    "evidence_status, verification_status "
                    "FROM vision_cache WHERE image_hash = ?",
                    (image_hash,),
                ).fetchone()
                if row:
                    cache_rows.append({
                        "file": image.name,
                        "sha256": row["image_hash"],
                        "recognition_status": row["recognition_status"],
                        "verification_status": row["verification_status"],
                        "evidence_status": row["evidence_status"],
                        "cached": True,
                    })
                else:
                    cache_rows.append({
                        "file": image.name,
                        "sha256": image_hash,
                        "recognition_status": "not_cached",
                        "verification_status": "unverified",
                        "evidence_status": "unverified",
                        "cached": False,
                    })
        finally:
            connection.close()

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        database = Database(Path(temp_dir.name) / "learning.db")
        database.initialize()
        runtime = TaskRuntime(database)
        task_id, created = runtime.create_task(
            student_id="S002",
            grade_profile_id="G3",
            subject="英语",
            source_date="12 月 25 日",
            source_folder=str(source),
            source_files=jpgs,
            academic_year="2026-2027",
            semester="上学期",
            grade="三年级",
        )
        self.assertTrue(task_id)
        runtime.transition(task_id, "vision_completed")

        material = MaterialData(
            title="三年级英语｜周末补习教材",
            student="妹妹",
            grade="三年级",
            subject="英语",
            date_name="12 月 25 日",
            overview=(
                "本周依据4张英语作业照片编写，主要涉及Unit7和Unit8的家庭、能力、"
                "固定搭配、词形变化、连词成句和听力题。卷面多数题目能看清，"
                "听力题没有音频或原文证据，因此不推断辨音薄弱点。"
            ),
            weak_points=[
                "固定搭配和介词：take pictures、draw a picture for、sing for you、for my family。",
                "词形变化和句法：child→children；good→well；三人称能与单复数搭配。",
                "连词成句：句首大写、句末标点、单词顺序和here you are等固定句型。",
                "听力证据不足：本次照片无音频或听力原文，听力题只列待核对，不下结论。",
            ],
            wrong_questions=[
                {
                    "question_number": "同步练习 三-8",
                    "question_text": "The child/children are very happy.",
                    "student_answer_raw": "child",
                    "error_reason": "复数主语对应复数名词；are提示主语不是单数。",
                    "solution": "根据are和上下文，将child改为children。",
                    "correct_answer": "children",
                },
                {
                    "question_number": "同步练习 四-5",
                    "question_text": "He can skate very ___。",
                    "student_answer_raw": "good",
                    "error_reason": "good是形容词，修饰skate这一动作应使用副词well。",
                    "solution": "把good改为well。",
                    "correct_answer": "well",
                },
                {
                    "question_number": "素养练习 C对话",
                    "question_text": "Eddie问句中询问Betty在哪个班。",
                    "student_answer_raw": "原填写被涂改，订正为What class are you in?",
                    "error_reason": "句型和班级信息对应不完整；原答案无法100%确认。",
                    "solution": "熟记询问班级的句型，答案放在对应语境中。",
                    "correct_answer": "What class are you in?",
                },
                {
                    "question_number": "随堂练习 任务一",
                    "student_answer_raw": "图中名字与人物对应写反",
                    "question_text": "在图中横线上写出唱歌、画画人物的名字。",
                    "error_reason": "人物身份和行为对应不清。",
                    "solution": "Leilei表示唱歌，Mingming表示画画。",
                    "correct_answer": "Leilei；Mingming",
                },
                {
                    "question_number": "随堂练习 任务三",
                    "student_answer_raw": "I can sing dance cook and draw.",
                    "question_text": "What can you do for your family?",
                    "error_reason": "并列动作缺少自然连接；写作句需要围绕自己的能力。",
                    "solution": "使用完整句型I can ... for my family。",
                    "correct_answer": "I can dance for my family.",
                },
            ],
            examples=[
                {
                    "title": "固定搭配",
                    "prompt": "用take pictures、draw a picture for或sing for you完成句子。",
                    "answer": "I can take pictures for my family.",
                },
                {
                    "title": "词形变化",
                    "prompt": "把child改成复数；用well补全He can skate very ___。",
                    "answer": "children；well",
                },
            ],
            exercises={
                "基础": [
                    Exercise("把It ___?改成完整句子，要求句首大写并有句号。", "Here you are.", "基础"),
                    Exercise("用词形：child的复数是___。", "children", "基础"),
                    Exercise("用副词补全：He can skate very ___.", "well", "基础"),
                ],
                "巩固": [
                    Exercise("用draw a picture for完成句子：I can ___。", "I can draw a picture for you.", "巩固"),
                    Exercise("用take pictures完成句子：We can ___ for our family.", "We can take pictures for our family.", "巩固"),
                    Exercise("连词成句：a / I / want / book", "I want a book.", "巩固"),
                ],
                "挑战": [
                    Exercise("用完整句回答：What can you do for your family?", "I can take pictures for my family.", "挑战"),
                    Exercise("连词成句：are / you / welcome", "You are welcome.", "挑战"),
                    Exercise("改正句子：The child are very happy.", "The children are very happy.", "挑战"),
                ],
            },
            study_suggestion="每次先听指令再口述答案，练习固定搭配和句首大写、句末标点。",
            parent_guidance="建议家长先让学生独立完成基础题，再核对巩固和挑战题。听力题需补充音频后再判定，不要把空白或无法确认直接当作错误。",
        )

        preview_dir = project / "reports" / "_preview"
        preview_dir.mkdir(parents=True, exist_ok=True)
        output = preview_dir / "real_english_周末补习教材_三年级_英语.pdf"
        generated_pdf = generate_pdf(material, output)
        self.assertTrue(generated_pdf.is_file())
        self.assertTrue(is_pdf(generated_pdf))
        self.assertFalse(list(preview_dir.glob("*.docx")))

        report = {
            "task_id": task_id,
            "task_created": created,
            "student": "妹妹",
            "grade": "三年级",
            "subject": "英语",
            "source_date": "12 月 25 日",
            "source_folder": str(source),
            "source_files": [path.name for path in jpgs],
            "image_count": len(jpgs),
            "recognition": cache_rows,
            "pdf_converter": find_pdf_converter(),
            "pdf": str(generated_pdf),
        }
        project_report = project / "reports" / "real_english_end_to_end.json"
        project_report.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        markdown = [
            "# 三年级英语真实作业端到端测试",
            "",
            f"- 任务ID：`{task_id}`",
            "- 学生：妹妹",
            "- 年级：三年级",
            "- 学科：英语",
            "- 日期：12 月 25 日",
            f"- 图片数量：{len(jpgs)}",
            "",
            "## 系统测试",
        ]
        for row in cache_rows:
            markdown.append(
                f"- {row['file']}：缓存={row['cached']}，识别状态={row['recognition_status']}，证据={row['evidence_status']}"
            )
        markdown.extend([
            "",
            "## 交付",
            f"- PDF：`{generated_pdf}`",
            "",
            "## 主要薄弱点",
            "- 固定搭配和介词",
            "- 词形变化和句法",
            "- 连词成句的大小写和标点",
            "- 听力题缺少音频证据",
        ])
        markdown_report = project / "reports" / "real_english_end_to_end.md"
        markdown_report.write_text("\n".join(markdown), encoding="utf-8")
        print(json.dumps({
            "task_id": task_id,
            "report": str(markdown_report),
            "pdf": str(generated_pdf),
        }, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
