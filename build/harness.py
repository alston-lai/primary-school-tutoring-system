"""Shared data structures for the six weekend study guides."""
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parent
OUT = ROOT.parent / "周末辅导教材_优化版"


def make_doc(**kw):
    d = dict(
        theme=kw.get("theme", {}), grade=kw.get("grade", ""), subject=kw.get("subject", ""), date=kw.get("date", ""),
        cover=kw.get("cover", {}),
        source=kw.get("source", ""),
        preflight=kw.get("preflight", ""),
        overview=kw.get("overview", {}),
        errors=kw.get("errors", []),
        errors_title=kw.get("errors_title", "错题精讲：把卡住的一步讲透"),
        errors_intro=kw.get("errors_intro", ""),
        answers_note=kw.get("answers_note", []),
        modules_intro=kw.get("modules_intro", ""),
        modules=kw.get("modules", []),
        practice=kw.get("practice", {}),
        answers=kw.get("answers", []),
        study=kw.get("study", {}),
        parent=kw.get("parent", {}),
        closing=kw.get("closing", ""),
    )
    return d


def save(doc, name):
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data" / f"{name}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
