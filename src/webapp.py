from __future__ import annotations

import os
from pathlib import Path

from flask import Flask, jsonify, request, send_file, send_from_directory

from .archiving import archive_task_source
from .config import PROJECT_ROOT, HOMEWORK_WORKSPACE_ROOT
from .db import Database
from .document import is_docx, is_pdf
from .tasks import TaskRuntime
from .backup import create_backup, restore_backup
from .logging_module import application_logger
from .math_material import MATH_MATERIAL_VERSION
from .model_config import ModelConfigStore
from .review import ReviewRuntime, utc_timestamp
from .review_material import generate_review_material, review_type_meta
from .task_runner import TaskExecutor

MAX_TASK_HISTORY_PAGES = 100


def create_app(database: Database | None = None) -> Flask:
    app = Flask(
        __name__,
        static_folder=str(PROJECT_ROOT / "web"),
        static_url_path="/static",
    )
    app.config["SECRET_KEY"] = "development-only-change-before-use"
    database = database or Database()
    database.initialize()
    runtime = TaskRuntime(database)
    review_runtime = ReviewRuntime(database)
    executor = TaskExecutor(database, workspace_root=HOMEWORK_WORKSPACE_ROOT)
    application_logger.info("Web应用初始化完成")

    connection = database.connect()
    try:
        pending_tasks = connection.execute(
            """
            SELECT task_id FROM task_records
            WHERE status IN ('pending', 'processing')
              AND processing_status NOT IN ('completed', 'failed', 'cancelled')
              AND deleted_at IS NULL
            ORDER BY created_at
            """
        ).fetchall()
    finally:
        connection.close()
    for row in pending_tasks:
        executor.submit(row["task_id"])


    @app.get("/api/logs")
    def get_logs():
        limit = request.args.get("limit", "200")
        level = request.args.get("level")
        try:
            limit_value = max(1, min(1000, int(limit)))
        except ValueError:
            limit_value = 200
        return jsonify({
            "success": True,
            "data": application_logger.get_entries(limit_value, level),
            "error": None,
        })

    @app.get("/api/system/status")
    def system_status():
        return jsonify({
            "success": True,
            "data": {"status": "ok", "database": str(database.path)},
            "error": None,
        })

    @app.get("/api/settings")
    def get_settings():
        connection = database.connect()
        students = [
            dict(row)
            for row in connection.execute(
                "SELECT student_id, display_name, active FROM students ORDER BY student_id"
            ).fetchall()
        ]
        grade_profiles = [
            dict(row)
            for row in connection.execute(
                """
                SELECT grade_profile_id, student_id, academic_year, semester,
                       grade, is_current
                FROM student_grade_profiles
                ORDER BY student_id, academic_year DESC, semester
                """
            ).fetchall()
        ]
        textbooks = [
            dict(row)
            for row in connection.execute(
                """
                SELECT sst.student_id, sst.academic_year, sst.semester,
                       sst.subject, sst.textbook_version_id, sst.is_current,
                       tv.publisher, tv.edition_name, tv.region,
                       tv.curriculum_standard, tv.textbook_name
                FROM student_subject_textbooks AS sst
                JOIN textbook_versions AS tv
                  ON tv.textbook_version_id = sst.textbook_version_id
                ORDER BY sst.student_id, sst.subject
                """
            ).fetchall()
        ]
        connection.close()

        store = ModelConfigStore()
        providers, models, routing = store.load()
        provider_status = {}
        for name, provider in providers.items():
            key_configured = bool(os.environ.get(provider.api_key_env))
            if not key_configured:
                try:
                    store.resolve_api_key(provider)
                    key_configured = True
                except RuntimeError:
                    key_configured = False
            provider_status[name] = {
                "name": provider.name,
                "base_url": provider.base_url,
                "api_key_env": provider.api_key_env,
                "enabled": provider.enabled,
                "key_configured": key_configured,
            }
        model_status = {
            name: {
                "name": name,
                "provider": model.provider,
                "model_id": model.model_id,
                "capabilities": list(model.capabilities),
                "enabled": model.enabled,
                "temperature": model.temperature,
                "max_tokens": model.max_tokens,
                "timeout_seconds": model.timeout_seconds,
                "display_name": model.display_name,
                "paid_fallback": model.paid_fallback,
                "reasoning_effort": model.reasoning_effort,
            }
            for name, model in models.items()
        }
        return jsonify({
            "success": True,
            "data": {
                "students": students,
                "grade_profiles": grade_profiles,
                "textbooks": textbooks,
                "providers": provider_status,
                "models": model_status,
                "routing": routing.__dict__,
                "homework_workspace": str(HOMEWORK_WORKSPACE_ROOT),
            },
            "error": None,
        })

    @app.put("/api/settings/grade")
    def save_grade_profile():
        body = request.get_json(silent=True) or {}
        required = ("student_id", "academic_year", "semester", "grade")
        missing = [key for key in required if not body.get(key)]
        if missing:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "VALIDATION_ERROR", "field_errors": {key: "required" for key in missing}},
            }), 400
        allowed_versions = {"人教版", "苏教版", "译林版"}
        textbook_fields = {
            "语文": body.get("chinese_textbook"),
            "数学": body.get("math_textbook"),
            "英语": body.get("english_textbook"),
        }
        invalid_versions = {
            subject: version
            for subject, version in textbook_fields.items()
            if version and version not in allowed_versions
        }
        if invalid_versions:
            return jsonify({
                "success": False,
                "data": None,
                "error": {
                    "code": "INVALID_TEXTBOOK_VERSION",
                    "message": "教材版本只能选择人教版、苏教版或译林版",
                    "field_errors": invalid_versions,
                },
            }), 400
        with database.transaction() as connection:
            connection.execute(
                "UPDATE student_grade_profiles SET is_current = 0 "
                "WHERE student_id = ?",
                (body["student_id"],),
            )
            cursor = connection.execute(
                """
                INSERT INTO student_grade_profiles(
                    student_id, academic_year, semester, grade, is_current
                ) VALUES (?, ?, ?, ?, 1)
                ON CONFLICT(student_id, academic_year, semester) DO UPDATE SET
                    grade = excluded.grade,
                    is_current = 1,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    body["student_id"],
                    body["academic_year"],
                    body["semester"],
                    body["grade"],
                ),
            )
            profile = connection.execute(
                """
                SELECT grade_profile_id FROM student_grade_profiles
                WHERE student_id = ? AND academic_year = ? AND semester = ?
                """,
                (body["student_id"], body["academic_year"], body["semester"]),
            ).fetchone()
            grade_profile_id = int(profile["grade_profile_id"])

            for subject, edition_name in textbook_fields.items():
                if not edition_name:
                    continue
                textbook_version_id = (
                    f"{body['student_id']}|{body['academic_year']}|"
                    f"{body['semester']}|{subject}|{edition_name}"
                )
                connection.execute(
                    """
                    INSERT INTO textbook_versions(
                        textbook_version_id, edition_name, grade, semester,
                        subject, is_active
                    ) VALUES (?, ?, ?, ?, ?, 1)
                    ON CONFLICT(textbook_version_id) DO UPDATE SET
                        edition_name = excluded.edition_name,
                        grade = excluded.grade,
                        semester = excluded.semester,
                        subject = excluded.subject,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        textbook_version_id,
                        edition_name,
                        body["grade"],
                        body["semester"],
                        subject,
                    ),
                )
                connection.execute(
                    "UPDATE student_subject_textbooks SET is_current = 0 "
                    "WHERE student_id = ? AND subject = ?",
                    (body["student_id"], subject),
                )
                connection.execute(
                    """
                    INSERT INTO student_subject_textbooks(
                        student_id, academic_year, semester, grade_profile_id,
                        subject, textbook_version_id, is_current
                    ) VALUES (?, ?, ?, ?, ?, ?, 1)
                    ON CONFLICT(student_id, academic_year, semester, subject) DO UPDATE SET
                        grade_profile_id = excluded.grade_profile_id,
                        textbook_version_id = excluded.textbook_version_id,
                        is_current = 1,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        body["student_id"],
                        body["academic_year"],
                        body["semester"],
                        grade_profile_id,
                        subject,
                        textbook_version_id,
                    ),
                )
        application_logger.info(
            "年级档案已更新：学生=%s，学年=%s，学期=%s，年级=%s",
            body["student_id"],
            body["academic_year"],
            body["semester"],
            body["grade"],
        )
        return jsonify({"success": True, "data": {"saved": True}, "error": None})

    @app.put("/api/settings/grades")
    def save_all_grade_profiles():
        body = request.get_json(silent=True) or {}
        students = body.get("students")
        if not isinstance(students, list) or not students:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "VALIDATION_ERROR", "field_errors": {"students": "required"}},
            }), 400

        allowed_versions = {"人教版", "苏教版", "译林版"}
        normalized = []
        for item in students:
            if item.get("student_id") not in {"S001", "S002"}:
                return jsonify({
                    "success": False,
                    "data": None,
                    "error": {"code": "VALIDATION_ERROR", "message": "只支持哥哥和妹妹"},
                }), 400
            required = ("academic_year", "semester", "grade")
            missing = [key for key in required if not item.get(key)]
            if missing:
                return jsonify({
                    "success": False,
                    "data": None,
                    "error": {"code": "VALIDATION_ERROR", "field_errors": {key: "required" for key in missing}},
                }), 400
            textbooks = {
                "语文": item.get("chinese_textbook"),
                "数学": item.get("math_textbook"),
                "英语": item.get("english_textbook"),
            }
            invalid = {subject: version for subject, version in textbooks.items()
                       if version and version not in allowed_versions}
            if invalid:
                return jsonify({
                    "success": False,
                    "data": None,
                    "error": {
                        "code": "INVALID_TEXTBOOK_VERSION",
                        "message": "教材版本只能选择人教版、苏教版或译林版",
                        "field_errors": invalid,
                    },
                }), 400
            normalized.append((item, textbooks))

        with database.transaction() as connection:
            for item, textbooks in normalized:
                connection.execute(
                    "UPDATE student_grade_profiles SET is_current = 0 "
                    "WHERE student_id = ?",
                    (item["student_id"],),
                )
                connection.execute(
                    """
                    INSERT INTO student_grade_profiles(
                        student_id, academic_year, semester, grade, is_current
                    ) VALUES (?, ?, ?, ?, 1)
                    ON CONFLICT(student_id, academic_year, semester) DO UPDATE SET
                        grade = excluded.grade,
                        is_current = 1,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        item["student_id"],
                        item["academic_year"],
                        item["semester"],
                        item["grade"],
                    ),
                )
                profile = connection.execute(
                    """
                    SELECT grade_profile_id FROM student_grade_profiles
                    WHERE student_id = ? AND academic_year = ? AND semester = ?
                    """,
                    (item["student_id"], item["academic_year"], item["semester"]),
                ).fetchone()
                grade_profile_id = int(profile["grade_profile_id"])
                for subject, edition_name in textbooks.items():
                    if not edition_name:
                        continue
                    textbook_version_id = (
                        f"{item['student_id']}|{item['academic_year']}|"
                        f"{item['semester']}|{subject}|{edition_name}"
                    )
                    connection.execute(
                        """
                        INSERT INTO textbook_versions(
                            textbook_version_id, edition_name, grade, semester,
                            subject, is_active
                        ) VALUES (?, ?, ?, ?, ?, 1)
                        ON CONFLICT(textbook_version_id) DO UPDATE SET
                            edition_name = excluded.edition_name,
                            grade = excluded.grade,
                            semester = excluded.semester,
                            subject = excluded.subject,
                            updated_at = CURRENT_TIMESTAMP
                        """,
                        (
                            textbook_version_id,
                            edition_name,
                            item["grade"],
                            item["semester"],
                            subject,
                        ),
                    )
                    connection.execute(
                        "UPDATE student_subject_textbooks SET is_current = 0 "
                        "WHERE student_id = ? AND subject = ?",
                        (item["student_id"], subject),
                    )
                    connection.execute(
                        """
                        INSERT INTO student_subject_textbooks(
                            student_id, academic_year, semester, grade_profile_id,
                            subject, textbook_version_id, is_current
                        ) VALUES (?, ?, ?, ?, ?, ?, 1)
                        ON CONFLICT(student_id, academic_year, semester, subject) DO UPDATE SET
                            grade_profile_id = excluded.grade_profile_id,
                            textbook_version_id = excluded.textbook_version_id,
                            is_current = 1,
                            updated_at = CURRENT_TIMESTAMP
                        """,
                        (
                            item["student_id"],
                            item["academic_year"],
                            item["semester"],
                            grade_profile_id,
                            subject,
                            textbook_version_id,
                        ),
                    )
        application_logger.info("哥哥和妹妹的年级档案已批量保存")
        return jsonify({
            "success": True,
            "data": {"saved": True, "student_count": len(normalized)},
            "error": None,
        })

    @app.put("/api/settings/model/<model_name>")
    def save_model_setting(model_name: str):
        body = request.get_json(silent=True) or {}
        required = ("provider", "model_id")
        missing = [key for key in required if not body.get(key)]
        if missing:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "VALIDATION_ERROR", "field_errors": {key: "required" for key in missing}},
            }), 400
        store = ModelConfigStore()
        raw_max_tokens = body.get("max_tokens")
        if raw_max_tokens is None or str(raw_max_tokens).strip().lower() in {"", "null", "none", "unlimited"}:
            max_tokens = None
        else:
            max_tokens = int(raw_max_tokens)
        try:
            store.save_model(
                model_name,
                provider=str(body["provider"]),
                model_id=str(body["model_id"]),
                capabilities=body.get("capabilities") or ["chat"],
                enabled=bool(body.get("enabled", True)),
                temperature=float(body.get("temperature", 0.1)),
                max_tokens=max_tokens,
                timeout_seconds=int(body.get("timeout_seconds", 300)),
            )
        except ValueError as exc:
            return jsonify({
                "success": False, "data": None,
                "error": {"code": "MODEL_NOT_ALLOWED", "message": str(exc)},
            }), 400
        application_logger.info("模型配置已更新：%s，模型=%s", model_name, body["model_id"])
        return jsonify({"success": True, "data": {"saved": True}, "error": None})

    @app.put("/api/settings/routing")
    def save_routing_setting():
        body = request.get_json(silent=True) or {}
        keys = (
            "vision_primary", "vision_fallback", "material", "material_fallback",
            "review", "review_fallback", "practice", "practice_fallback",
            "audit", "audit_fallback", "quality_audit", "quality_audit_fallback",
            "last_resort",
        )
        try:
            ModelConfigStore().save_routing({key: body.get(key) for key in keys if key in body})
        except ValueError as exc:
            return jsonify({
                "success": False, "data": None,
                "error": {"code": "MODEL_NOT_ALLOWED", "message": str(exc)},
            }), 400
        application_logger.info("模型路由已更新")
        return jsonify({"success": True, "data": {"saved": True}, "error": None})

    @app.put("/api/settings/model/<model_name>/api-key")
    def save_model_api_key(model_name: str):
        body = request.get_json(silent=True) or {}
        api_key = str(body.get("api_key") or "")
        if not api_key:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "VALIDATION_ERROR", "field_errors": {"api_key": "required"}},
            }), 400
        store = ModelConfigStore()
        providers, models, _ = store.load()
        model = models.get(model_name)
        if not model:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "MODEL_NOT_FOUND", "message": "模型不存在"},
            }), 404
        provider = providers.get(model.provider)
        if not provider:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "PROVIDER_NOT_FOUND", "message": "Provider不存在"},
            }), 404
        os.environ[provider.api_key_env] = api_key
        application_logger.info("模型API Key已在当前进程中配置：模型=%s", model_name)
        return jsonify({
            "success": True,
            "data": {"configured": True, "persistence": "current_process"},
            "error": None,
        })

    @app.get("/api/workspace/root")
    def workspace_root():
        root = HOMEWORK_WORKSPACE_ROOT
        return jsonify({
            "success": True,
            "data": {
                "root": str(root),
                "exists": root.is_dir(),
            },
            "error": None,
        })

    @app.post("/api/workspace/prepare")
    def workspace_prepare():
        body = request.get_json(silent=True) or {}
        parts = []
        for key, label, required in (("grade", "年级", True), ("subject", "学科", True), ("date", "日期", False)):
            raw = str(body.get(key) or "").strip()
            if not raw:
                if not required:
                    continue
                return jsonify({
                    "success": False,
                    "data": None,
                    "error": {
                        "code": "VALIDATION_ERROR",
                        "message": f"请先填写{label}",
                        "field_errors": {key: "required"},
                    },
                }), 400
            if "/" in raw or "\\" in raw or raw in {".", ".."} or "\x00" in raw:
                return jsonify({
                    "success": False,
                    "data": None,
                    "error": {
                        "code": "INVALID_PATH",
                        "message": f"{label}不能包含路径分隔符",
                    },
                }), 400
            parts.append(raw)
        root = HOMEWORK_WORKSPACE_ROOT.resolve()
        target = (root.joinpath(*parts)).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return jsonify({
                "success": False,
                "data": None,
                "error": {
                    "code": "PATH_OUTSIDE_WORKSPACE",
                    "message": "只能浏览小学辅导资料目录",
                },
            }), 400
        existing = target
        while existing != root and not existing.is_dir():
            existing = existing.parent
        if not existing.is_dir():
            existing = root
        return jsonify({
            "success": True,
            "data": {
                "root": str(root),
                "path": str(existing),
                "requested": str(target),
                "matched": existing == target,
            },
            "error": None,
        })

    @app.get("/api/workspace/list")
    def workspace_list():
        requested = request.args.get("path") or str(HOMEWORK_WORKSPACE_ROOT)
        root = HOMEWORK_WORKSPACE_ROOT.resolve()
        candidate = Path(requested).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            return jsonify({
                "success": False,
                "data": None,
                "error": {
                    "code": "PATH_OUTSIDE_WORKSPACE",
                    "message": "只能浏览小学辅导资料目录",
                },
            }), 400
        if not candidate.is_dir():
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "DIRECTORY_NOT_FOUND", "message": "目录不存在"},
            }), 404
        directories = [
            {"name": item.name, "path": str(item)}
            for item in sorted(candidate.iterdir(), key=lambda item: item.name)
            if item.is_dir() and not item.name.startswith(".")
        ]
        files = [
            {"name": item.name, "path": str(item), "size": item.stat().st_size}
            for item in sorted(candidate.iterdir(), key=lambda item: item.name)
            if item.is_file() and item.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif"}
        ]
        parent = str(candidate.parent) if candidate != root else None
        return jsonify({
            "success": True,
            "data": {
                "root": str(root),
                "current": str(candidate),
                "parent": parent,
                "directories": directories,
                "files": files,
            },
            "error": None,
        })

    @app.post("/api/backup/create")
    def backup_create():
        body = request.get_json(silent=True) or {}
        backup_dir = body.get("backup_dir") or (PROJECT_ROOT / "backups")
        try:
            result = create_backup(database, backup_dir)
            return jsonify({"success": True, "data": result, "error": None})
        except Exception as exc:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "BACKUP_FAILED", "message": str(exc)},
            }), 400

    @app.post("/api/backup/restore")
    def backup_restore():
        body = request.get_json(silent=True) or {}
        backup_path = body.get("backup_path")
        if not backup_path:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "VALIDATION_ERROR", "field_errors": {"backup_path": "required"}},
            }), 400
        try:
            result = restore_backup(database, backup_path)
            database.initialize()
            return jsonify({"success": True, "data": result, "error": None})
        except Exception as exc:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "RESTORE_FAILED", "message": str(exc)},
            }), 400

    def task_file(task: dict, path: Path, suffix: str) -> Path | None:
        if not task["source_folder"]:
            return None
        source = Path(task["source_folder"]).resolve()
        file = path.resolve()
        if (source.is_relative_to(HOMEWORK_WORKSPACE_ROOT.resolve())
                and file.parent == source and file.suffix.lower() == suffix and file.is_file()):
            return file
        return None

    def task_pdf(task: dict) -> Path | None:
        if task["status"] != "completed" or not task.get("pdf_path"):
            return None
        file = task_file(task, Path(task["pdf_path"]), ".pdf")
        return file if file and is_pdf(file) else None

    def task_docx(task: dict) -> Path | None:
        if task["status"] != "completed" or not task.get("docx_path"):
            return None
        file = task_file(task, Path(task["docx_path"]), ".docx")
        return file if file and is_docx(file) else None

    @app.get("/api/tasks")
    def list_tasks():
        page_arg = request.args.get("page")
        page_size_arg = request.args.get("page_size")
        paginated = page_arg is not None or page_size_arg is not None
        page = 1
        page_size = 10
        if paginated:
            try:
                page = int(page_arg) if page_arg is not None else 1
                page_size = int(page_size_arg) if page_size_arg is not None else 10
            except (TypeError, ValueError):
                return jsonify({
                    "success": False,
                    "data": None,
                    "error": {"code": "VALIDATION_ERROR", "message": "分页参数必须是整数"},
                }), 400
            if page < 1 or page > MAX_TASK_HISTORY_PAGES:
                return jsonify({
                    "success": False,
                    "data": None,
                    "error": {
                        "code": "VALIDATION_ERROR",
                        "message": f"页码必须在 1 到 {MAX_TASK_HISTORY_PAGES} 之间",
                    },
                }), 400
            if page_size < 1 or page_size > 100:
                return jsonify({
                    "success": False,
                    "data": None,
                    "error": {"code": "VALIDATION_ERROR", "message": "每页数量必须在 1 到 100 之间"},
                }), 400

        columns = (
            "task_id, student_id, grade, subject, source_date, "
            "status, processing_status, archive_status, image_total, "
            "image_current, created_at, source_folder, processing_config_hash, "
            "pdf_path, docx_path, error_step, processing_error, archive_error"
        )
        connection = database.connect()
        try:
            if paginated:
                total = connection.execute(
                    "SELECT COUNT(*) FROM task_records WHERE deleted_at IS NULL"
                ).fetchone()[0]
                rows = connection.execute(
                    f"SELECT {columns} FROM task_records "
                    "WHERE deleted_at IS NULL ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (page_size, (page - 1) * page_size),
                ).fetchall()
            else:
                total = 0
                rows = connection.execute(
                    f"SELECT {columns} FROM task_records "
                    "WHERE deleted_at IS NULL ORDER BY created_at DESC"
                ).fetchall()
        finally:
            connection.close()
        tasks = []
        for row in rows:
            task = dict(row)
            docx = task_docx(task)
            pdf = task_pdf(task)
            task["docx_name"] = docx.name if docx else None
            task["can_download_docx"] = bool(docx)
            task["pdf_name"] = pdf.name if pdf else None
            task["can_download_pdf"] = bool(pdf)
            for key in ("source_folder", "processing_config_hash", "pdf_path", "docx_path"):
                task.pop(key, None)
            tasks.append(task)
        payload = {
            "success": True,
            "data": tasks,
            "error": None,
        }
        if paginated:
            total_pages = min((total + page_size - 1) // page_size, MAX_TASK_HISTORY_PAGES)
            payload["pagination"] = {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": total_pages,
                "max_pages": MAX_TASK_HISTORY_PAGES,
                "has_prev": page > 1,
                "has_next": page < total_pages,
            }
        return jsonify(payload)

    @app.get("/api/tasks/<task_id>")
    def get_task(task_id: str):
        task = runtime.get_task(task_id)
        if not task:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "TASK_NOT_FOUND", "message": "任务不存在"},
            }), 404
        return jsonify({"success": True, "data": task, "error": None})

    @app.get("/api/tasks/<task_id>/docx")
    def download_task_docx(task_id: str):
        task = runtime.get_task(task_id)
        docx = task_docx(task) if task else None
        if docx is None:
            return jsonify({"success": False, "data": None, "error": {
                "code": "DOCX_NOT_AVAILABLE", "message": "此任务没有可下载的 Word 文档",
            }}), 404
        return send_file(
            docx,
            mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            as_attachment=True,
        )

    @app.get("/api/tasks/<task_id>/pdf")
    def download_task_pdf(task_id: str):
        task = runtime.get_task(task_id)
        pdf = task_pdf(task) if task else None
        if pdf is None:
            return jsonify({"success": False, "data": None, "error": {
                "code": "PDF_NOT_AVAILABLE", "message": "此任务没有可下载的 PDF",
            }}), 404
        return send_file(pdf, mimetype="application/pdf", as_attachment=True)

    @app.delete("/api/tasks/<task_id>")
    def delete_task(task_id: str):
        if not executor.delete_task(task_id):
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "TASK_NOT_FOUND", "message": "任务已删除或不存在"},
            }), 404
        return jsonify({"success": True, "data": {"task_id": task_id}, "error": None})

    @app.put("/api/tasks/<task_id>/image-progress")
    def update_image_progress(task_id: str):
        body = request.get_json(silent=True) or {}
        try:
            current = int(body["image_current"])
            total = int(body["image_total"]) if body.get("image_total") is not None else None
            progress = runtime.set_image_progress(task_id, current, total)
        except KeyError as exc:
            missing = exc.args[0]
            if missing == "image_current":
                return jsonify({
                    "success": False,
                    "data": None,
                    "error": {"code": "VALIDATION_ERROR", "field_errors": {"image_current": "required"}},
                }), 400
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "TASK_NOT_FOUND", "message": "任务不存在"},
            }), 404
        except (ValueError, TypeError) as exc:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "VALIDATION_ERROR", "message": str(exc)},
            }), 400
        application_logger.info(
            "任务图片进度：%s，%s/%s",
            task_id,
            progress["image_current"],
            progress["image_total"],
        )
        return jsonify({"success": True, "data": progress, "error": None})

    @app.post("/api/tasks/<task_id>/archive")
    def archive_task(task_id: str):
        task = runtime.get_task(task_id)
        if not task:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "TASK_NOT_FOUND", "message": "任务不存在"},
            }), 404
        if task["status"] != "completed":
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "TASK_NOT_COMPLETED", "message": "任务尚未完成，不能归档"},
            }), 400
        try:
            result = archive_task_source(
                runtime,
                task_id,
                workspace_root=HOMEWORK_WORKSPACE_ROOT,
            )
        except Exception as exc:
            application_logger.error("任务归档请求失败：task_id=%s，错误=%s", task_id, str(exc))
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "ARCHIVE_FAILED", "message": str(exc)},
            }), 500
        if result.get("status") == "archive_failed":
            return jsonify({
                "success": False,
                "data": result,
                "error": {"code": "ARCHIVE_FAILED", "message": result.get("error") or "归档失败"},
            }), 500
        return jsonify({
            "success": True,
            "data": {"task_id": task_id, **result},
            "error": None,
        })

    @app.post("/api/tasks/<task_id>/retry")
    def retry_task(task_id: str):
        task = runtime.get_task(task_id)
        if not task:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "TASK_NOT_FOUND", "message": "任务不存在"},
            }), 404
        if task["status"] not in {"pending", "failed", "cancelled", "processing"}:
            return jsonify({
                "success": True,
                "data": {"started": False, "reason": "任务已完成，无需重试"},
                "error": None,
            })
        if task["status"] in {"failed", "cancelled"}:
            with database.transaction() as connection:
                connection.execute(
                    "UPDATE task_records SET status='pending', "
                    "processing_status='pending', processing_error=NULL, "
                    "error_step=NULL, archive_status='archive_pending', archive_error=NULL, "
                    "image_current=0, started_at=NULL, updated_at=CURRENT_TIMESTAMP "
                    "WHERE task_id=? AND deleted_at IS NULL AND status IN ('failed', 'cancelled')",
                    (task_id,),
                )
        started = executor.submit(task_id)
        application_logger.info(
            "任务重试请求：task_id=%s，已启动=%s",
            task_id,
            started,
        )
        return jsonify({
            "success": True,
            "data": {"started": started},
            "error": None,
        })

    @app.post("/api/tasks")
    def create_task():
        body = request.get_json(silent=True) or {}
        required = ("student_id", "grade_profile_id", "subject", "source_date", "source_folder")
        missing = [key for key in required if not body.get(key)]
        if missing:
            application_logger.warning("任务创建参数缺失：%s", ", ".join(missing))
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "VALIDATION_ERROR", "field_errors": {key: "required" for key in missing}},
            }), 400
        source_folder = Path(body["source_folder"])
        try:
            source_folder.resolve().relative_to(HOMEWORK_WORKSPACE_ROOT.resolve())
        except ValueError:
            application_logger.warning("任务目录越界：%s", str(source_folder))
            return jsonify({
                "success": False,
                "data": None,
                "error": {
                    "code": "PATH_OUTSIDE_WORKSPACE",
                    "message": "只能选择小学辅导资料目录中的作业文件夹",
                },
            }), 400
        from .workspace import Workspace
        try:
            files = Workspace(source_folder.parent).scan_source_folder(source_folder)
            task_id, created = runtime.create_task(
                student_id=body["student_id"],
                grade_profile_id=str(body["grade_profile_id"]),
                subject=body["subject"],
                source_date=body["source_date"],
                source_folder=str(source_folder),
                source_files=files,
                processing_config_hash=MATH_MATERIAL_VERSION if body["subject"] == "数学" else "m1-default",
                grade=body.get("grade"),
                academic_year=body.get("academic_year"),
                semester=body.get("semester"),
                textbook_snapshot=body.get("textbook_snapshot"),
            )
        except Exception as exc:
            application_logger.error("任务创建失败：%s", str(exc))
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "TASK_CREATE_FAILED", "message": str(exc)},
            }), 400
        application_logger.info(
            "任务创建成功：%s，学生=%s，学科=%s，文件数=%s",
            task_id,
            body["student_id"],
            body["subject"],
            len(files),
        )
        executor.submit(task_id)
        return jsonify({
            "success": True,
            "data": {"task_id": task_id, "created": created},
            "error": None,
        })

    def review_record(review_task_id: str) -> dict | None:
        connection = database.connect()
        try:
            row = connection.execute(
                """
                SELECT rt.*, s.display_name AS student_name
                FROM review_tasks AS rt
                LEFT JOIN students AS s ON s.student_id = rt.student_id
                WHERE rt.review_task_id = ?
                """,
                (review_task_id,),
            ).fetchone()
        finally:
            connection.close()
        return dict(row) if row else None

    def review_response_data(row: dict) -> dict:
        docx = Path(row["docx_path"]) if row.get("docx_path") else None
        docx_ok = bool(docx and docx.is_file())
        pdf = Path(row["pdf_path"]) if row.get("pdf_path") else None
        pdf_ok = bool(pdf and pdf.is_file())
        meta = review_type_meta(row.get("review_type") or "")
        return {
            "review_task_id": row["review_task_id"],
            "student_id": row["student_id"],
            "student_name": row.get("student_name")
            or ("哥哥" if row["student_id"] == "S001" else "妹妹" if row["student_id"] == "S002" else row["student_id"]),
            "grade": row.get("grade"),
            "subject": row.get("subject"),
            "academic_year": row.get("academic_year"),
            "semester": row.get("semester"),
            "review_type": row.get("review_type"),
            "type_label": meta["short"],
            "title": meta["title"],
            "period_start": row.get("period_start"),
            "period_end": row.get("period_end"),
            "source_task_count": row.get("source_task_count") or 0,
            "source_question_count": row.get("source_question_count") or 0,
            "status": row.get("status"),
            "snapshot_status": row.get("snapshot_status"),
            "batch_no": row.get("batch_no"),
            "created_at": row.get("created_at"),
            "completed_at": row.get("completed_at"),
            "error_message": row.get("error_message"),
            "docx_name": docx.name if docx_ok else None,
            "can_download_docx": docx_ok,
            "pdf_name": pdf.name if pdf_ok else None,
            "can_download_pdf": pdf_ok,
        }

    @app.get("/api/reviews")
    def list_reviews():
        connection = database.connect()
        try:
            rows = connection.execute(
                """
                SELECT rt.*, s.display_name AS student_name
                FROM review_tasks AS rt
                LEFT JOIN students AS s ON s.student_id = rt.student_id
                ORDER BY rt.created_at DESC, rt.batch_no DESC
                """
            ).fetchall()
        finally:
            connection.close()
        return jsonify({
            "success": True,
            "data": [review_response_data(dict(row)) for row in rows],
            "error": None,
        })

    @app.get("/api/reviews/<review_task_id>")
    def get_review(review_task_id: str):
        row = review_record(review_task_id)
        if not row:
            return jsonify({
                "success": False,
                "data": None,
                "error": {"code": "REVIEW_NOT_FOUND", "message": "复习任务不存在"},
            }), 404
        data = review_response_data(row)
        try:
            snapshot = review_runtime.get_review_snapshot(review_task_id)
            data["knowledge_points"] = snapshot.get("knowledge_points", [])
            data["source_tasks"] = snapshot.get("source_tasks", [])
        except KeyError:
            data["knowledge_points"] = []
            data["source_tasks"] = []
        return jsonify({"success": True, "data": data, "error": None})

    @app.post("/api/reviews")
    def create_review():
        body = request.get_json(silent=True) or {}
        student_id = str(body.get("student_id") or "").strip()
        subject = str(body.get("subject") or "").strip()
        review_type = str(body.get("review_type") or "").strip()
        field_errors = {}
        if student_id not in {"S001", "S002"}:
            field_errors["student_id"] = "请选择学生"
        if subject not in {"语文", "数学", "英语"}:
            field_errors["subject"] = "请选择学科"
        if review_type not in {"midterm", "final", "monthly"}:
            field_errors["review_type"] = "请选择期中、期末或月度复习"
        if field_errors:
            return jsonify({
                "success": False,
                "data": None,
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "请检查学生、学科和复习类型",
                    "field_errors": field_errors,
                },
            }), 400
        connection = database.connect()
        try:
            profile_row = connection.execute(
                """
                SELECT * FROM student_grade_profiles
                WHERE student_id = ?
                ORDER BY is_current DESC, grade_profile_id DESC
                LIMIT 1
                """,
                (student_id,),
            ).fetchone()
            textbook_row = None
            if profile_row:
                textbook_row = connection.execute(
                    """
                    SELECT tv.publisher, tv.edition_name, tv.curriculum_standard,
                           tv.region, tv.textbook_name, tv.textbook_code
                    FROM student_subject_textbooks AS sst
                    JOIN textbook_versions AS tv
                      ON tv.textbook_version_id = sst.textbook_version_id
                    WHERE sst.student_id = ? AND sst.academic_year = ?
                      AND sst.semester = ? AND sst.subject = ?
                      AND sst.is_current = 1
                    LIMIT 1
                    """,
                    (
                        student_id,
                        profile_row["academic_year"],
                        profile_row["semester"],
                        subject,
                    ),
                ).fetchone()
        finally:
            connection.close()
        if not profile_row:
            return jsonify({
                "success": False,
                "data": None,
                "error": {
                    "code": "GRADE_PROFILE_REQUIRED",
                    "message": "请先在系统设置中保存该学生的年级档案",
                },
            }), 400
        profile = dict(profile_row)
        grade = profile["grade"]
        academic_year = profile["academic_year"]
        semester = profile["semester"]
        textbook_snapshot = None
        if textbook_row:
            textbook_snapshot = {
                "subject": subject,
                "grade": grade,
                "semester": semester,
                **dict(textbook_row),
            }
        period_end = utc_timestamp()
        period_start, period_end = review_runtime.resolve_period(
            student_id=student_id,
            grade=grade,
            subject=subject,
            review_type=review_type,
            period_end=period_end,
        )
        sources = review_runtime.source_tasks(
            student_id=student_id,
            grade=grade,
            subject=subject,
            period_end=period_end,
        )
        if not sources:
            meta = review_type_meta(review_type)
            return jsonify({
                "success": False,
                "data": None,
                "error": {
                    "code": "NO_REVIEW_SOURCES",
                    "message": (
                        f"所选范围内暂无已完成的作业，无法生成{meta['short']}资料。"
                        "请先完成至少一次作业识别并生成周末教材。"
                    ),
                },
            }), 400
        force_new = bool(body.get("force_new"))
        snapshot = review_runtime.create_snapshot(
            student_id=student_id,
            grade=grade,
            subject=subject,
            review_type=review_type,
            period_start=period_start,
            period_end=period_end,
            academic_year=academic_year,
            semester=semester,
            textbook_snapshot=textbook_snapshot,
            force_new=force_new,
        )
        review_task_id = snapshot["review_task_id"]
        row = review_record(review_task_id)
        data = review_response_data(row) if row else {}
        if (
            not force_new
            and row
            and row["status"] == "completed"
            and (
                (row.get("docx_path") and Path(row["docx_path"]).is_file())
                or (row.get("pdf_path") and Path(row["pdf_path"]).is_file())
            )
        ):
            return jsonify({
                "success": True,
                "data": {**data, "reused": True, "generated": False},
                "error": None,
            })
        result = generate_review_material(
            database,
            review_task_id,
            output_root=HOMEWORK_WORKSPACE_ROOT,
        )
        row = review_record(review_task_id)
        data = review_response_data(row) if row else data
        if not result.get("success"):
            return jsonify({
                "success": False,
                "data": {**data, "generated": False},
                "error": {
                    "code": "REVIEW_GENERATION_FAILED",
                    "message": result.get("error") or "复习资料生成失败",
                },
            }), 500
        return jsonify({
            "success": True,
            "data": {**data, "reused": False, "generated": True},
            "error": None,
        }), 201

    @app.get("/api/reviews/<review_task_id>/docx")
    def download_review_docx(review_task_id: str):
        row = review_record(review_task_id)
        path = Path(row["docx_path"]) if row and row.get("docx_path") else None
        if not path or not path.is_file():
            return jsonify({
                "success": False,
                "data": None,
                "error": {
                    "code": "REVIEW_DOCX_NOT_AVAILABLE",
                    "message": "此复习资料暂无可下载的 Word 文档",
                },
            }), 404
        return send_file(
            path,
            mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            as_attachment=True,
        )

    @app.get("/api/reviews/<review_task_id>/pdf")
    def download_review_pdf(review_task_id: str):
        row = review_record(review_task_id)
        path = Path(row["pdf_path"]) if row and row.get("pdf_path") else None
        if not path or not path.is_file():
            return jsonify({
                "success": False,
                "data": None,
                "error": {
                    "code": "REVIEW_PDF_NOT_AVAILABLE",
                    "message": "此复习资料暂无可下载的 PDF",
                },
            }), 404
        return send_file(path, mimetype="application/pdf", as_attachment=True)

    web_root = PROJECT_ROOT / "web"

    @app.get("/")
    def index():
        index_file = web_root / "index.html"
        if index_file.exists():
            return send_from_directory(web_root, "index.html")
        return """
        <!doctype html>
        <html><head><meta charset=\"utf-8\"><title>小学辅导系统</title></head>
        <body><h1>小学辅导系统</h1><p>桌面工作台正在初始化。</p></body></html>
        """

    return app
