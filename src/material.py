from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Exercise:
    prompt: str
    answer: str
    level: str
    explanation: str = ""
    work_lines: int = 1


@dataclass
class MaterialData:
    title: str
    student: str
    grade: str
    subject: str
    date_name: str
    overview: str
    weak_points: list[str] = field(default_factory=list)
    wrong_questions: list[dict] = field(default_factory=list)
    examples: list[dict] = field(default_factory=list)
    exercises: dict[str, list[Exercise]] = field(default_factory=dict)
    parent_guidance: str = ""
    study_suggestion: str = ""
    sources: list[str] = field(default_factory=list)
    strengths: list[str] = field(default_factory=list)
    pending_review: list[str] = field(default_factory=list)
    knowledge_modules: list[dict] = field(default_factory=list)
    study_steps: list[str] = field(default_factory=list)
    parent_checklist: list[str] = field(default_factory=list)
    # 优化版排版数据；为空时沿用旧版纯文本排版，保证已有测试与历史数据可读。
    premium: dict = field(default_factory=dict)
    manual_review: list[dict] = field(default_factory=list)
    manual_review_sources: list[dict] = field(default_factory=list)
