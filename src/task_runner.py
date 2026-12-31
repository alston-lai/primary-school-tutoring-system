from __future__ import annotations

import hashlib
import threading
from queue import Queue, Empty
from pathlib import Path

from .archiving import archive_task_source
from .config import HOMEWORK_WORKSPACE_ROOT
from .db import Database
from .document import generate_docx
from .experience_store import ExperienceStore
from .logging_module import application_logger
from .material import Exercise, MaterialData
from .math_material import compile_math_material, question_records, review_math
from .language_material import compile_language_pipeline
from .model_config import vision_config_fingerprint
from .model_gateway import (
    VISION_PROMPT_VERSION,
    VISION_SCHEMA_VERSION,
    ModelGateway,
)
from .recognition_cache import RecognitionCache
from .task_cancellation import TaskCancellation, TaskCancelled
from .tasks import TaskRuntime, weekly_docx_path
from .learning import LearningRepository, QuestionResult


class TaskExecutor:
    def __init__(self, database: Database, *, workspace_root: Path | None = None) -> None:
        self.database = database
        self.workspace_root = Path(workspace_root) if workspace_root is not None else HOMEWORK_WORKSPACE_ROOT
        self.runtime = TaskRuntime(database)
        self.gateway = ModelGateway()
        self.gateway.set_usage_sink(database.record_model_usage)
        self.cache = RecognitionCache(database)
        self.experience_store = ExperienceStore(database.path)
        self.lock = threading.Lock()
        self.running: dict[str, TaskCancellation] = {}
        self.queue: Queue[str] = Queue()
        self.worker_thread: threading.Thread | None = None
        self.active_task_id: str | None = None
        self.waiting_tasks: list[str] = []

    def submit(self, task_id: str) -> bool:
        with self.lock:
            if task_id in self.running:
                return False
            task = self.runtime.get_task(task_id)
            if not task or task["status"] not in {"pending", "processing"}:
                return False
            waiting_ahead = len(self.waiting_tasks) + (1 if self.active_task_id else 0)
            self.running[task_id] = TaskCancellation()
            self.waiting_tasks.append(task_id)
            self.queue.put(task_id)
            if self.worker_thread is None or not self.worker_thread.is_alive():
                self.worker_thread = threading.Thread(
                    target=self._worker_loop,
                    name="task-worker",
                    daemon=True,
                )
                self.worker_thread.start()
        if waiting_ahead:
            application_logger.info(
                "任务进入排队：task_id=%s，前方等待任务数=%s",
                task_id,
                waiting_ahead,
            )
        else:
            application_logger.info("任务后台执行已启动：task_id=%s", task_id)
        return True

    def delete_task(self, task_id: str) -> bool:
        with self.lock:
            if not self.runtime.delete_task(task_id):
                return False
            if cancellation := self.running.get(task_id):
                cancellation.cancel()
        application_logger.info("已从任务历史删除任务：task_id=%s", task_id)
        return True

    def _worker_loop(self) -> None:
        while True:
            try:
                task_id = self.queue.get(timeout=1)
            except Empty:
                continue
            with self.lock:
                self.active_task_id = task_id
                if task_id in self.waiting_tasks:
                    self.waiting_tasks.remove(task_id)
                waiting_left = len(self.waiting_tasks)
            application_logger.info(
                "任务出队开始执行：task_id=%s，队列剩余=%s",
                task_id,
                waiting_left,
            )
            try:
                self._run(task_id)
            except Exception as exc:
                application_logger.error(
                    "任务执行线程异常：task_id=%s，错误=%s",
                    task_id,
                    str(exc),
                )
                try:
                    self.runtime.set_error(
                        task_id,
                        "task_worker",
                        "TASK_EXECUTION_FAILED",
                        str(exc),
                    )
                except Exception:
                    pass
            finally:
                with self.lock:
                    self.running.pop(task_id, None)
                    self.active_task_id = None
                self.queue.task_done()

    def _run(self, task_id: str) -> None:
        with self.lock:
            cancellation = self.running.get(task_id) or TaskCancellation()

        def publish(staging: Path, output: Path) -> None:
            with self.lock:
                cancellation.check()
                if not self.runtime.get_task(task_id):
                    raise TaskCancelled()
                staging.replace(output)

        self.gateway.cancellation = cancellation
        step = "inputs"
        try:
            cancellation.check()
            task = self.runtime.get_task(task_id)
            if not task:
                return
            if task["status"] not in {"pending", "processing"}:
                application_logger.info(
                    "任务无需重复执行：task_id=%s，状态=%s",
                    task_id,
                    task["status"],
                )
                return

            application_logger.info(
                "任务开始处理：task_id=%s，学生=%s，学科=%s，图片数=%s",
                task_id,
                task["student_id"],
                task["subject"],
                task["image_total"] or 0,
            )
            self.runtime.transition(task_id, "processing", "开始处理作业图片")

            source_folder = Path(task["source_folder"])
            files = [
                item
                for item in sorted(source_folder.iterdir(), key=lambda item: item.name)
                if item.is_file()
                and item.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif"}
            ]
            total = len(files)
            is_math = task["subject"] == "数学"
            self.runtime.set_image_progress(task_id, 0, total)
            self.runtime.transition(task_id, "inputs_validated", "源图片清单已校验")

            from .manual_review_document import load_manual_review_for_task
            manual_document = load_manual_review_for_task(
                source_folder, subject=task["subject"], grade=task.get("grade") or "",
            )

            step = "vision"
            recognized: list[dict] = []
            failures: list[str] = []
            manual_index_only = bool(manual_document and manual_document.get("index_only"))
            if manual_document:
                task["_manual_review_document"] = manual_document
            if manual_document and not manual_index_only:
                for image_set in manual_document["images"]:
                    recognized.append({
                        "file": image_set["image"],
                        "image_hash": image_set["image_hash"],
                        "parsed": {"page_title": Path(image_set["image"]).stem,
                                   "questions": image_set["questions"]},
                    })
                self.runtime.set_image_progress(task_id, total, total)
                application_logger.info(
                    "发现人工核查标准文档，跳过整页题目识别：task_id=%s，文档=%s，标准错题=%s，覆盖照片=%s",
                    task_id, manual_document["source"],
                    sum(len(item["questions"]) for item in manual_document["images"]),
                    len(manual_document["images"]),
                )
            self.gateway.reload_config()
            self.gateway.begin_task(task_id, self.gateway.config_store.task_token_budget())
            providers, models, routing = self.gateway.providers, self.gateway.models, self.gateway.routing
            model_name = routing.vision_primary
            model = models.get(model_name) if model_name else None
            model_id = model.model_id if model else model_name or "未配置"

            legacy_hash = hashlib.sha256(
                self.gateway.config_store.path.read_bytes()
            ).hexdigest()
            primary_hash = (
                vision_config_fingerprint(providers[model.provider], model, task["subject"])
                if model and model.provider in providers else legacy_hash
            )

            for index, image in enumerate(files if not (manual_document and not manual_index_only) else [], 1):
                cancellation.check()
                application_logger.info(
                    "开始处理第%s张图片，共%s张：%s",
                    index,
                    total,
                    image.name,
                )
                self.runtime.set_image_progress(task_id, index, total)
                image_hash = hashlib.sha256(image.read_bytes()).hexdigest()

                cached = self.cache.get(
                    image_hash=image_hash,
                    preprocessing_version="image-v1",
                    model_id=model_id,
                    model_config_hash=primary_hash,
                    prompt_version=VISION_PROMPT_VERSION,
                    schema_version=VISION_SCHEMA_VERSION,
                )
                if cached is None:
                    cached = self.cache.get(
                        image_hash=image_hash, preprocessing_version="image-v1", model_id=model_id,
                        model_config_hash=legacy_hash, prompt_version=VISION_PROMPT_VERSION,
                        schema_version=VISION_SCHEMA_VERSION,
                    )
                fallback = models.get(routing.vision_fallback)
                if cached is None and fallback and fallback.enabled and fallback.provider in providers:
                    cached = self.cache.get(
                        image_hash=image_hash, preprocessing_version="image-v1", model_id=fallback.model_id,
                        model_config_hash=vision_config_fingerprint(providers[fallback.provider], fallback, task["subject"]),
                        prompt_version=VISION_PROMPT_VERSION, schema_version=VISION_SCHEMA_VERSION,
                    )
                if cached is not None and (not is_math or cached.get("questions")):
                    from .question_scope import exclude_english_listening
                    cached = exclude_english_listening([{"parsed": cached}], task["subject"])[0]["parsed"]
                    application_logger.info(
                        "第%s张图片处理成功（缓存命中）：%s",
                        index,
                        image.name,
                    )
                    recognized.append({"file": image.name, "image_hash": image_hash, "parsed": cached})
                    self.runtime.set_image_progress(task_id, index, total)
                    continue

                try:
                    response = self.gateway.recognize_image(
                        image,
                        model_name,
                        task["subject"],
                    )
                    cancellation.check()
                    parsed = response.get("parsed")
                    if parsed is not None:
                        from .question_scope import exclude_english_listening
                        parsed = exclude_english_listening([{"parsed": parsed}], task["subject"])[0]["parsed"]
                    if parsed is None or (is_math and not parsed.get("questions")):
                        application_logger.error(
                            "第%s张图片处理失败：%s，原因=没有可用的识别结果",
                            index,
                            image.name,
                        )
                        failures.append(image.name)
                        self.runtime.set_image_progress(task_id, index, total)
                        continue

                    used_model = models.get(response.get("fallback_model"), model)
                    self.cache.put(
                        image_hash=image_hash,
                        preprocessing_version="image-v1",
                        model_id=used_model.model_id if used_model else model_id,
                        model_config_hash=vision_config_fingerprint(
                            providers[used_model.provider], used_model, task["subject"],
                        ) if used_model and used_model.provider in providers else primary_hash,
                        prompt_version=VISION_PROMPT_VERSION,
                        schema_version=VISION_SCHEMA_VERSION,
                        recognition_status="success",
                        parsed=parsed,
                        evidence_status="mixed",
                        verification_status="unverified",
                    )
                    application_logger.info(
                        "第%s张图片处理成功：%s",
                        index,
                        image.name,
                    )
                    recognized.append({"file": image.name, "image_hash": image_hash, "parsed": parsed})
                except TaskCancelled:
                    raise
                except Exception as exc:
                    application_logger.error(
                        "第%s张图片处理失败：%s，错误=%s",
                        index,
                        image.name,
                        str(exc),
                    )
                    failures.append(image.name)
                self.runtime.set_image_progress(task_id, index, total)

            cancellation.check()
            self.runtime.transition(task_id, "vision_completed", "图片识别阶段完成")
            step = "verification"
            learning_repository = LearningRepository(self.database)
            language_material = None
            if is_math:
                application_logger.info("数学卷面复核开始：task_id=%s", task_id)
                questions, cases = review_math(
                    self.gateway, task, recognized,
                    experience_store=self.experience_store,
                )
                question_results = question_records(task, questions, cases)
                application_logger.info(
                    "数学卷面复核完成：task_id=%s，识别题目=%s，复核小题=%s",
                    task_id, len(questions), len(cases),
                )
            elif any((item.get("parsed") or {}).get("questions") for item in recognized):
                # 语文/英语与数学共用同一套证据链：复核案例 → 教材 → 独立审校。
                application_logger.info(
                    "%s卷面复核与教材编写开始：task_id=%s",
                    task["subject"],
                    task_id,
                )
                question_results, language_material = compile_language_pipeline(
                    self.gateway, task, recognized, failures,
                    experience_store=self.experience_store,
                )
                application_logger.info(
                    "%s个性化教材编写完成：task_id=%s，题目记录=%s，题卡=%s",
                    task["subject"], task_id, len(question_results),
                    len(language_material.premium.get("errors", [])) if language_material.premium else 0,
                )
            elif task["subject"] == "英语" and recognized:
                from .premium_builder import manual_only_material
                question_results = []
                language_material = manual_only_material(task, [], [])
                language_material.overview = "听力题已跳过，本次没有可处理的非听力题目。"
                language_material.premium["overview"]["letter"] = [language_material.overview]
            else:
                # 无任何题目证据时保留旧版兼容行为（历史任务/删除测试），不调用模型编造内容。
                question_results = []
            self.runtime.transition(task_id, "verification_completed", "识别结果校验阶段完成")

            step = "analysis"
            if question_results and not is_math:
                with self.lock:
                    cancellation.check()
                    learning_repository.save_questions(
                        task_id=task_id,
                        student_id=task["student_id"],
                        grade=task["grade"],
                        subject=task["subject"],
                        textbook_snapshot=task["textbook_snapshot"],
                        questions=question_results,
                        update_existing=True,
                    )
                application_logger.info(
                    "题目记录保存完成：task_id=%s，题目数=%s",
                    task_id,
                    len(question_results),
                )
            self.runtime.transition(task_id, "analysis_saved", "本次识别结果已保存")

            cancellation.check()
            step = "material"
            if is_math:
                application_logger.info("个性化数学讲义编写开始：task_id=%s", task_id)
                material = compile_math_material(
                    self.gateway, task, recognized, failures, questions, cases,
                    experience_store=self.experience_store,
                )
                # Compilation can downgrade rejected explanations; persist final statuses.
                with self.lock:
                    cancellation.check()
                    learning_repository.save_questions(
                        task_id=task_id, student_id=task["student_id"],
                        grade=task["grade"], subject=task["subject"],
                        textbook_snapshot=task["textbook_snapshot"],
                        questions=question_records(task, questions, cases),
                        update_existing=True,
                    )
            elif language_material is not None:
                material = language_material
            else:
                material = self._build_material(task, recognized, failures)
            cancellation.check()
            from .premium_builder import attach_manual_source_images
            attach_manual_source_images(material, task)
            self.runtime.transition(task_id, "material_generated", "辅导材料数据已生成")

            step = "docx"
            docx_path = generate_docx(
                material,
                weekly_docx_path(task, personalized=is_math or bool(getattr(material, "premium", None))),
                publish=publish,
                cancellation=cancellation,
            )
            cancellation.check()
            self.runtime.transition(task_id, "docx_generated", f"DOCX已生成：{docx_path}", docx_path=docx_path)
            self.runtime.transition(task_id, "completed", "任务处理完成，可下载 Word 文档")
            try:
                cancellation.check()
                if self.runtime.get_task(task_id):
                    archive_task_source(
                        self.runtime,
                        task_id,
                        workspace_root=self.workspace_root,
                    )
            except TaskCancelled:
                raise
            except Exception as exc:
                application_logger.error(
                    "任务归档异常：task_id=%s，错误=%s",
                    task_id,
                    str(exc),
                )
                try:
                    self.runtime.set_archive_status(task_id, "archive_failed", str(exc))
                except Exception:
                    pass
            finalized = self.runtime.get_task(task_id)
            if finalized:
                archive_ok = finalized["archive_status"] == "archive_completed"
                try:
                    self.experience_store.record_task_outcome(task_id, "success" if archive_ok else "failed")
                    if archive_ok:
                        self.experience_store.publish_task_experiences(task_id)
                    else:
                        self.experience_store.quarantine_task(task_id, "任务归档未完成")
                except Exception as exp_error:
                    application_logger.warning("经验库收尾失败：task_id=%s，%s", task_id, exp_error)
                application_logger.info(
                    "任务归档收尾完成：task_id=%s，archive_status=%s",
                    task_id,
                    finalized["archive_status"],
                )
        except TaskCancelled:
            try:
                self.experience_store.record_task_outcome(task_id, "cancelled")
                self.experience_store.quarantine_task(task_id, "任务已停止")
            except Exception:
                pass
            application_logger.info("后台任务已停止：task_id=%s", task_id)
        except Exception as exc:
            if not self.runtime.get_task(task_id):
                return
            application_logger.error(
                "任务执行失败：task_id=%s，错误=%s",
                task_id,
                str(exc),
            )
            try:
                self.experience_store.record_task_outcome(task_id, "failed")
                self.experience_store.quarantine_task(task_id, "任务执行失败")
            except Exception:
                pass
            try:
                self.runtime.set_error(task_id, step, "TASK_EXECUTION_FAILED", str(exc))
            except Exception:
                pass
        finally:
            try:
                usage = self.database.usage_for_task(task_id)
                if usage.get("calls"):
                    token_limit = self.gateway.token_usage().get("token_limit")
                    application_logger.info(
                        "模型用量汇总：task_id=%s，调用=%s次，Token=%s（输入=%s，输出=%s），预算=%s",
                        task_id, usage.get("calls"), usage.get("total_tokens"),
                        usage.get("prompt_tokens"), usage.get("completion_tokens"),
                        token_limit if token_limit is not None else "不限制",
                    )
            except Exception:
                pass
            self.gateway.cancellation = None
            self.gateway.begin_task(None, None)

    @staticmethod
    def _unreviewed_records(task_id: str, recognized: list[dict]) -> list[QuestionResult]:
        records = []
        for item in recognized:
            image = item["file"]
            image_id = hashlib.sha256(image.encode("utf-8")).hexdigest()[:8]
            for index, question in enumerate(item["parsed"].get("questions") or [], 1):
                evidence = str(question.get("evidence_status") or "unverified")
                original = question.get("student_answer_raw")
                confidence = question.get("confidence")
                steps = question.get("calculation_steps")
                records.append(QuestionResult(
                    question_record_id=f"{task_id}-{image_id}-{index}",
                    question_number=str(question.get("question_id") or index),
                    question_text=str(question.get("question_text") or ""),
                    student_answer_raw=None if original is None else str(original),
                    teacher_correction_raw=None, independent_retry_answer=None, correct_answer=None,
                    answer_status="unanswered" if evidence == "clear" else "uncertain",
                    evidence_status=evidence,
                    confidence=float(confidence) if isinstance(confidence, (int, float)) else None,
                    uncertainty_reason=question.get("uncertainty_reason") or None,
                    source_image=image, image_hash=item["image_hash"],
                    verification_source="model_only", verification_rule_version="question-save-v1",
                    calculation_steps=steps if isinstance(steps, list) else [],
                ))
        return records

    def _build_material(
        self,
        task: dict,
        recognized: list[dict],
        failures: list[str],
    ) -> MaterialData:
        subject = task["subject"]
        grade = task["grade"] or "学生"
        student_name = "哥哥" if task["student_id"] == "S001" else "妹妹"
        wrong_questions: list[dict] = []

        if subject == "英语":
            weak_points = [
                "固定搭配和介词",
                "词形变化和句法",
                "连词成句的大小写和标点",
            ]
            overview = (
                f"本周依据{len(recognized)}张已识别作业照片编写。"
                "听力题无音频或原文证据时不推断辨音薄弱点。"
            )
            study_suggestion = "先口述句子，再检查固定搭配、句首大写和句末标点。"
            parent_guidance = "建议家长先让学生独立完成基础题，再核对巩固和挑战题。听力题补充音频后再判定。"
            exercises = {
                "基础": [
                    Exercise("把child改成复数形式。", "children", "基础"),
                    Exercise("补全：He can skate very ___.", "well", "基础"),
                    Exercise("连词成句：a / I / want / book", "I want a book.", "基础"),
                ],
                "巩固": [
                    Exercise("用take pictures完成句子。", "I can take pictures for my family.", "巩固"),
                    Exercise("用draw a picture for完成句子。", "I can draw a picture for you.", "巩固"),
                    Exercise("连词成句：are / you / welcome", "You are welcome.", "巩固"),
                ],
                "挑战": [
                    Exercise("回答：What can you do for your family?", "I can take pictures for my family.", "挑战"),
                    Exercise("改正：The child are very happy.", "The children are very happy.", "挑战"),
                    Exercise("用完整句回答：What class are you in?", "I'm in Class 5.", "挑战"),
                ],
            }
        else:
            weak_points = ["字词辨析", "阅读理解", "标点和书面表达"]
            overview = f"本周依据{len(recognized)}张已识别作业照片编写。"
            study_suggestion = "先读题，再圈关键词，最后逐项检查答案。"
            parent_guidance = "建议先让学生独立完成，再核对字词、标点和表达完整性。"
            exercises = {
                "基础": [
                    Exercise("默写本周重点字词。", "以卷面为准", "基础"),
                    Exercise("给句子补充合适标点。", "按句意填写", "基础"),
                    Exercise("读词组，选择正确字。", "按卷面核对", "基础"),
                ],
                "巩固": [
                    Exercise("用一个新词造句。", "句子完整、意思清楚", "巩固"),
                    Exercise("概括一段阅读的主要意思。", "突出人物、事情和结果", "巩固"),
                    Exercise("修改病句中的重复或缺失。", "保留原意并使表达完整", "巩固"),
                ],
                "挑战": [
                    Exercise("根据材料写一段完整表达。", "分句清楚、内容完整", "挑战"),
                    Exercise("解释一个成语并造句。", "解释准确、句子通顺", "挑战"),
                    Exercise("用一段话概括阅读内容。", "中心明确、无遗漏关键信息", "挑战"),
                ],
            }

        if failures:
            weak_points.append("未识别图片待补充核验")

        return MaterialData(
            title=f"{grade}{subject}｜周末补习教材",
            student=student_name,
            grade=grade,
            subject=subject,
            date_name=task["source_date"],
            overview=overview,
            weak_points=weak_points,
            wrong_questions=wrong_questions,
            examples=[],
            exercises=exercises,
            study_suggestion=study_suggestion,
            parent_guidance=parent_guidance,
        )
