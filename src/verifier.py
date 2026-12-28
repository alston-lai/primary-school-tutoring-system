from __future__ import annotations

import ast
import operator
import re
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from typing import Any


ARITHMETIC_ERROR = "ARITHMETIC_UNVERIFIABLE"


def calculate_expression(expression: str) -> Decimal | None:
    normalized = (
        expression.strip()
        .replace("×", "*")
        .replace("÷", "/")
        .replace("＝", "=")
        .replace("x", "*")
        .replace("−", "-")
        .replace("（", "(")
        .replace("）", ")")
        .replace("[", "(")
        .replace("]", ")")
        .replace(" ", "")
    )
    if "=" in normalized:
        normalized = normalized.rsplit("=", 1)[-1]
    normalized = normalized.replace("……", "/")

    allowed = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.USub: operator.neg,
        ast.UAdd: operator.pos,
    }

    def evaluate(node: ast.AST) -> Decimal:
        if isinstance(node, ast.Expression):
            return evaluate(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return Decimal(str(node.value))
        if isinstance(node, ast.BinOp) and type(node.op) in allowed:
            left = evaluate(node.left)
            right = evaluate(node.right)
            if isinstance(node.op, ast.Div) and right == 0:
                raise ZeroDivisionError
            result = allowed[type(node.op)](left, right)
            return result if isinstance(result, Decimal) else Decimal(str(result))
        if isinstance(node, ast.UnaryOp) and type(node.op) in allowed:
            return allowed[type(node.op)](evaluate(node.operand))
        raise ValueError

    try:
        tree = ast.parse(normalized, mode="eval")
        return evaluate(tree)
    except (SyntaxError, ValueError, TypeError, ZeroDivisionError, InvalidOperation):
        return None


def normalize_answer(value: Any) -> str:
    if value is None:
        return ""
    text = str(value)
    replacements = {
        "（": "(",
        "）": ")",
        "×": "x",
        "÷": "/",
        "＋": "+",
        "－": "-",
        "，": ",",
        "。": "",
        "平方厘米": "cm²",
        "平方分米": "dm²",
        "平方米": "m²",
    }
    for source, target in replacements.items():
        text = text.replace(source, target)
    normalized = "".join(text.lower().split())
    numeric = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)", normalized)
    if numeric:
        try:
            decimal_value = Decimal(numeric.group(1))
            if decimal_value == decimal_value.to_integral():
                return str(decimal_value.to_integral())
            return format(decimal_value.normalize(), "f")
        except InvalidOperation:
            pass
    return normalized


def verify_answer(student_answer: Any, expression: str) -> dict[str, Any]:
    correct = calculate_expression(expression)
    if correct is None:
        return {
            "answer_status": "uncertain",
            "verified_correct_answer": None,
            "verification_source": "python",
            "verification_rule_version": "arithmetic-v1",
            "error_code": ARITHMETIC_ERROR,
        }
    correct_text = format(correct, "f")
    if correct == correct.to_integral():
        correct_text = str(correct.to_integral())
    student_text = normalize_answer(student_answer)
    correct_normalized = normalize_answer(correct_text)
    return {
        "answer_status": "correct" if student_text and student_text == correct_normalized else "incorrect",
        "verified_correct_answer": correct_text,
        "verification_source": "python_arithmetic",
        "verification_rule_version": "arithmetic-v1",
        "error_code": None,
    }


def calculate_rectangle_area(length: Decimal | str | int, width: Decimal | str | int) -> Decimal:
    return Decimal(str(length)) * Decimal(str(width))


def calculate_rectangle_perimeter(length: Decimal | str | int, width: Decimal | str | int) -> Decimal:
    return (Decimal(str(length)) + Decimal(str(width))) * 2


def calculate_cropped_rectangle(
    length: Decimal | str | int,
    width: Decimal | str | int,
    cut_length: Decimal | str | int,
    cut_width: Decimal | str | int,
) -> dict[str, Decimal]:
    length_decimal = Decimal(str(length))
    width_decimal = Decimal(str(width))
    cut_length_decimal = Decimal(str(cut_length))
    cut_width_decimal = Decimal(str(cut_width))
    return {
        "area": length_decimal * width_decimal - cut_length_decimal * cut_width_decimal,
        "perimeter": (length_decimal + width_decimal) * 2,
    }


_UNIT_PATTERN = (
    r"(?:平方厘米|平方分米|平方米|立方厘米|立方分米|立方米|千米|公里|厘米|毫米|分米|"
    r"千克|公斤|克|吨|小时|分钟|秒|天|周|个月|年|元|角|分|个|道|人|本|页|次|箱|盒|"
    r"袋|支|只|张|块|根|条|位|岁|层|间|组|辆|台|棵|朵|面|件|双|套|米|升|毫升|%|"
    r"cm²|dm²|m²|cm|dm|mm|km|kg|g|ml|l)"
)


def _numeric_check_result(result: str) -> str | None:
    """Extract the numeric part of a check result, allowing a trailing unit like 22天."""
    cleaned = normalize_answer(result)
    match = re.match(r"^([+-]?\d+(?:\.\d+)?)", cleaned)
    if not match:
        return None
    trailing = cleaned[match.end():]
    if trailing and not re.fullmatch(_UNIT_PATTERN, trailing, flags=re.IGNORECASE):
        return None
    return match.group(1)


def verify_math_checks(checks: Any) -> bool:
    """Independently recompute the declared numerical checks; reject malformed input."""
    if not isinstance(checks, list) or not checks or len(checks) > 12:
        return False
    for check in checks:
        if not isinstance(check, dict):
            return False
        expression = check.get("expression")
        raw_result = check.get("result")
        kind = check.get("kind", "exact")
        if (
            not isinstance(expression, str)
            or not re.fullmatch(r"[0-9.+−*/×÷()（）\[\] -]{1,100}", expression)
            or isinstance(raw_result, bool)
            or not isinstance(raw_result, (str, int, float))
        ):
            return False
        result = str(raw_result).strip()
        if not result or len(result) > 80:
            return False
        value = calculate_expression(expression)
        if value is None:
            return False
        if kind == "round":
            value = value.to_integral_value(rounding=ROUND_HALF_UP)
        elif kind == "ceil":
            value = value.to_integral_value(rounding=ROUND_CEILING)
        elif kind == "floor":
            value = value.to_integral_value(rounding=ROUND_FLOOR)
        elif kind == "remainder":
            division = re.fullmatch(r"(\d+)\s*[÷/]\s*([1-9]\d*)", expression)
            if not division:
                return False
            quotient, remainder = divmod(int(division[1]), int(division[2]))
            if not re.fullmatch(
                rf"{quotient}(?:(?:[.…]+余?)|(?:个?余)){remainder}",
                normalize_answer(result),
            ):
                return False
            continue
        elif kind == "compare":
            expected = ">" if value > 0 else "<" if value < 0 else "="
            if result.translate(str.maketrans("＞＜＝", "><=")).strip() != expected:
                return False
            continue
        elif kind != "exact":
            return False
        numeric_result = _numeric_check_result(result)
        if numeric_result is None:
            return False
        try:
            if value != Decimal(numeric_result):
                return False
        except InvalidOperation:
            return False
    return True


def answer_contains_checked_result(answer: str, checks: list[dict]) -> bool:
    """Require at least one recomputed result to appear in the published answer."""
    normalized = normalize_answer(answer).translate(str.maketrans("＞＜＝", "><="))
    normalized = re.sub(r"(?<=\d)[,，](?=\d{3}(?:\D|$))", "", normalized)
    numbers = re.findall(r"(?<![\d.])[+-]?\d+(?:\.\d+)?", normalized)
    for check in checks:
        result = str(check.get("result", "")).strip().translate(str.maketrans("＞＜＝", "><="))
        kind = check.get("kind")
        if kind == "compare":
            if result in normalized:
                return True
        elif kind == "remainder":
            expected = re.findall(r"\d+", result)
            divisions = re.findall(r"(\d+)(?:[.…]+余?|[,，、]?(?:个)?余(?:数)?(?:是|为|=)?)(\d+)", normalized)
            if tuple(expected) in divisions:
                return True
        else:
            numeric_result = _numeric_check_result(result)
            if numeric_result is None:
                continue
            try:
                if any(Decimal(number) == Decimal(numeric_result) for number in numbers):
                    return True
            except InvalidOperation:
                continue
    return False
