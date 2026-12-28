from __future__ import annotations

import argparse
import json
import hashlib
from pathlib import Path

from .config import PROJECT_ROOT
from .db import Database
from .tasks import TaskRuntime
from .workspace import Workspace
from .model_gateway import ModelGateway, VISION_PROMPT_VERSION, VISION_SCHEMA_VERSION
from .model_config import vision_config_fingerprint
from .recognition_cache import RecognitionCache
from .learning import LearningRepository, QuestionResult
from .logging_module import application_logger


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="xiaoxue-fudao")
    subcommands = parser.add_subparsers(dest="command", required=True)

    init = subcommands.add_parser("init-db", help="初始化SQLite数据库")
    init.set_defaults(handler="init-db")

    create = subcommands.add_parser("create-task", help="创建并登记作业任务")
    create.add_argument("--student", choices=["哥哥", "妹妹"], required=True)
    create.add_argument("--grade-profile", required=True)
    create.add_argument("--subject", choices=["语文", "数学", "英语"], required=True)
    create.add_argument("--date", required=True)
    create.add_argument("--folder", required=True)
    create.set_defaults(handler="create-task")

    show = subcommands.add_parser("show-task")
    show.add_argument("task_id")
    show.set_defaults(handler="show-task")

    recognize = subcommands.add_parser("recognize-image", help="识别一张作业图片")
    recognize.add_argument("--image", required=True)
    recognize.add_argument("--model")
    recognize.add_argument("--subject", choices=["语文", "数学", "英语"], default="数学")
    recognize.set_defaults(handler="recognize-image")

    weak = subcommands.add_parser("weak-points", help="查询学生薄弱知识点")
    weak.add_argument("--student", choices=["哥哥", "妹妹"], required=True)
    weak.add_argument("--subject", choices=["语文", "数学", "英语"], required=True)
    weak.set_defaults(handler="weak-points")

    serve = subcommands.add_parser("serve", help="启动桌面Web服务")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=5050)
    serve.set_defaults(handler="serve")

    return parser


def main() -> int:
    args = build_parser().parse_args()
    database = Database()

    if args.handler == "init-db":
        database.initialize()
        print(json.dumps({"database": str(database.path), "initialized": True}, ensure_ascii=False))
        return 0

    database.initialize()
    runtime = TaskRuntime(database)

    if args.handler == "create-task":
        workspace = Workspace(PROJECT_ROOT.parent / "小学辅导")
        folder = Path(args.folder)
        files = workspace.scan_source_folder(folder)
        student_id = "S001" if args.student == "哥哥" else "S002"
        task_id, created = runtime.create_task(
            student_id=student_id,
            grade_profile_id=args.grade_profile,
            subject=args.subject,
            source_date=args.date,
            source_folder=str(folder),
            source_files=files,
        )
        print(json.dumps({"task_id": task_id, "created": created}, ensure_ascii=False))
        return 0

    if args.handler == "show-task":
        task = runtime.get_task(args.task_id)
        print(json.dumps(task, ensure_ascii=False) if task else json.dumps({"error": "TASK_NOT_FOUND"}, ensure_ascii=False))
        return 0

    if args.handler == "weak-points":
        student_id = "S001" if args.student == "哥哥" else "S002"
        repository = LearningRepository(database)
        print(json.dumps(
            {
                "student": args.student,
                "subject": args.subject,
                "weak_points": repository.get_weak_points(student_id, args.subject),
            },
            ensure_ascii=False,
        ))
        return 0

    if args.handler == "serve":
        from .webapp import create_app
        app = create_app(database)
        app.run(host=args.host, port=args.port, debug=False)
        return 0

    if args.handler == "recognize-image":
        image = Path(args.image)
        if not image.is_file():
            application_logger.error("图片识别失败：图片不存在，文件=%s", str(image))
            print(json.dumps({"error": "IMAGE_NOT_FOUND", "path": str(image)}, ensure_ascii=False))
            return 1
        gateway = ModelGateway()
        providers, models, routing = gateway.config_store.load()
        model_name = args.model or routing.vision_primary
        if not model_name:
            print(json.dumps({"error": "MODEL_NOT_CONFIGURED"}, ensure_ascii=False))
            return 1
        model = models[model_name]
        image_hash = hashlib.sha256(image.read_bytes()).hexdigest()
        vision_hash = vision_config_fingerprint(providers[model.provider], model, args.subject)
        legacy_hash = hashlib.sha256(gateway.config_store.path.read_bytes()).hexdigest()
        cache = RecognitionCache(database)
        cached = cache.get(
            image_hash=image_hash,
            preprocessing_version="image-v1",
            model_id=model.model_id,
            model_config_hash=vision_hash,
            prompt_version=VISION_PROMPT_VERSION,
            schema_version=VISION_SCHEMA_VERSION,
        )
        if cached is None:
            cached = cache.get(
                image_hash=image_hash, preprocessing_version="image-v1", model_id=model.model_id,
                model_config_hash=legacy_hash, prompt_version=VISION_PROMPT_VERSION,
                schema_version=VISION_SCHEMA_VERSION,
            )
        if cached is not None:
            application_logger.info(
                "图片识别缓存命中：文件=%s",
                image.name,
            )
            print(json.dumps({
                "cache_hit": True,
                "model_name": model_name,
                "image_hash": image_hash,
                "parsed": cached,
            }, ensure_ascii=False))
            return 0
        response = gateway.recognize_image(image, model_name, args.subject)
        used_model = models.get(response.get("fallback_model"), model)
        cache.put(
            image_hash=image_hash,
            preprocessing_version="image-v1",
            model_id=used_model.model_id,
            model_config_hash=vision_config_fingerprint(providers[used_model.provider], used_model, args.subject),
            prompt_version=VISION_PROMPT_VERSION,
            schema_version=VISION_SCHEMA_VERSION,
            recognition_status="success" if response.get("parsed") is not None else "failed",
            parsed=response.get("parsed"),
            evidence_status="mixed",
            verification_status="unverified",
        )
        print(json.dumps({
            "cache_hit": False,
            "model_name": response.get("fallback_model") or model_name,
            "fallback_used": bool(response.get("fallback_used")),
            "provider": response.get("provider"),
            "image_hash": image_hash,
            "latency_seconds": response.get("latency_seconds"),
            "prompt_tokens": response.get("prompt_tokens"),
            "completion_tokens": response.get("completion_tokens"),
            "total_tokens": response.get("total_tokens"),
            "parsed": response.get("parsed"),
        }, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
