"""诊断视觉识别：对指定图片调用当前 VISION prompt，打印批改痕迹与关键题。"""
from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from src.model_gateway import ModelGateway


def main() -> int:
    image = sys.argv[1]
    subject = sys.argv[2] if len(sys.argv) > 2 else "语文"
    gateway = ModelGateway()
    gateway.reload_config()
    started = time.time()
    result = gateway.recognize_image(image, subject=subject)
    elapsed = round(time.time() - started, 1)
    parsed = result.get("parsed") or result
    questions = parsed.get("questions") or []
    print(json.dumps({
        "image": Path(image).name,
        "subject": subject,
        "elapsed": elapsed,
        "model": result.get("model_name"),
        "count": len(questions),
        "marks": Counter(q.get("teacher_mark") for q in questions),
    }, ensure_ascii=False, default=dict))
    for q in questions:
        print(
            q.get("question_id"),
            "| mark=", q.get("teacher_mark"),
            "| ev=", str(q.get("marking_evidence"))[:70],
            "| ans=", str(q.get("student_answer_raw"))[:35],
            "| q=", str(q.get("question_text"))[:90].replace("\n", " / "),
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
