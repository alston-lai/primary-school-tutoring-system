from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, ROUND_HALF_UP

from .verifier import calculate_expression, normalize_answer


def _case(stem, original, part, topic, answer, diagnosis, steps, check, expression, result, kind="exact"):
    return {
        "question": stem, "student_answer": original, "part": part, "topic": topic,
        "answer": answer, "diagnosis": diagnosis, "steps": steps, "check": check,
        "status": "incorrect" if diagnosis else "correct",
        "checks": [{"expression": expression, "result": result, "kind": kind}],
    }


def _column_calculations(stem: str, original: str) -> list[dict]:
    if "竖式" not in stem and not re.fullmatch(r"(?:计算[:：]?\s*)?[0-9]+[×÷][0-9]+\s*=?", stem):
        return []
    cases = []
    for left, op, right in dict.fromkeys(re.findall(r"(\d+)\s*([×÷])\s*(\d+)", stem)):
        expression = f"{left}{op}{right}"
        answer = re.search(rf"(?<!\d){left}\s*{op}\s*{right}\s*=\s*(\d+(?:[.…]+(?:余)?\d+|余\d+)?)", original)
        if not answer and len(re.findall(r"[×÷]", stem)) == 1 and re.fullmatch(r"\d+", original):
            observed = original
        elif answer:
            observed = answer[1]
        else:
            continue
        first, second = int(left), int(right)
        if op == "×":
            product = first * second
            correct = normalized = str(product)
            tens, ones = divmod(second, 10)
            steps = [
                f"把{second}拆成{tens * 10}和{ones}，分别与{first}相乘。",
                f"{first}×{tens * 10}={first * tens * 10}；{first}×{ones}={first * ones}。",
                f"把两个部分积相加：{first * tens * 10}+{first * ones}={product}。",
            ]
            check = "用乘法交换因数再算，或先按整十数估算积的大小。"
            topic = "乘法笔算与部分积"
            kind = "exact"
            matches = normalize_answer(observed) == correct
        else:
            if not second:
                continue
            quotient, remainder = divmod(first, second)
            normalized = f"{quotient}余{remainder}"
            correct = normalized if remainder else str(quotient)
            steps = [
                f"{second}×{quotient}={second * quotient}，且{second}×{quotient + 1}={second * (quotient + 1)}>{first}，所以商是{quotient}。",
                f"{first}−{second * quotient}={remainder}，余数比除数{second}小。",
            ]
            check = f"用商×除数＋余数验算：{quotient}×{second}+{remainder}={first}。"
            topic = "除法笔算与验算"
            kind = "remainder"
            matches = re.sub(r"[.…]+余?", "余", observed) == normalized or (not remainder and observed == correct)
        diagnosis = "" if matches else (
            f"卷面写的是{observed}，与{expression}的计算结果不同。{topic}时，逐步核对每个数字和运算。"
        )
        cases.append(_case(f"计算 {expression}。", observed, expression, topic, correct, diagnosis,
                           steps, check, expression, normalized, kind))
    return cases


def _minimum_reading_days(stem: str, original: str) -> list[dict]:
    limits = re.search(r"每天(?:阅读|读|看)(\d+)\s*[~～至—-]\s*(\d+)页", stem)
    remaining = re.search(r"还剩\s*(\d+)页", stem)
    total = re.search(r"(?:页数[:：]?|书(?:有|共|一共)?)(\d+)页", stem)
    observed = re.findall(r"(\d+)\s*[（(]?天", original)
    if not (limits and remaining and total and observed and re.search(r"最少.*?多少天", stem)):
        return []
    low, high = int(limits[1]), int(limits[2])
    read = int(total[1]) - int(remaining[1])
    if not 0 < low <= high or read <= 0:
        return []
    days = (read + high - 1) // high
    if days * low > read:
        return []
    reported = int(observed[-1])
    diagnosis = ""
    if reported != days:
        diagnosis = "已读页数一定。要求天数最少，应先看每天最多能读多少页。"
        if re.search(rf"÷\s*{low}\s*=", original) and low < high:
            diagnosis = f"把“天数最少”理解成“每天读得最少”，所以除以了{low}。应按每天最多{high}页来估算最少天数。"
    steps = [f"已经读了{total[1]}−{remaining[1]}={read}（页）。",
             f"每天最多读{high}页。{read}÷{high}" + (f"={days}（天）。" if read % high == 0 else f"有余数，要多算一天，至少{days}天。")]
    if read % high:
        check = f"{days - 1}天至多读{(days - 1) * high}页，读不完；{days}天阅读量范围是{days * low}至{days * high}页，包含{read}页。"
    else:
        check = f"{days}×{high}={read}（页），而少一天读不够{read}页。"
    return [_case(stem, original, "", "最多与最少", f"{days}天", diagnosis, steps, check,
                  f"({total[1]}-{remaining[1]})/{high}", str(days), "ceil")]


def _scaled_walking_time(stem: str, original: str) -> list[dict]:
    measurement = re.search(r"走(\d+)步的时间(?:大约|约)?是(\d+)秒", stem)
    values = re.findall(r"(\d+)\s*对应\s*(\d+)", original)
    if not measurement or not values or "保留整数" not in stem or not re.search(r"小时|\(时\)|单位[:：]\s*时", stem):
        return []
    base, seconds = int(measurement[1]), int(measurement[2])
    if not base:
        return []
    cases = []
    for target, observed in values:
        expression = f"{target}/{base}*{seconds}/3600"
        hours = calculate_expression(expression)
        if hours is None:
            continue
        rounded = str(hours.to_integral_value(rounding=ROUND_HALF_UP))
        stem_part = f"走{base}步大约用{seconds}秒，走{target}步约用多少小时？（得数保留整数）"
        diagnosis = "" if rounded == observed else "要从每组的秒数开始按比例放大，换成小时后最后一步才取整。"
        steps = [f"有{target}÷{base}组这样的步数，每组{seconds}秒；先求共用多少秒。",
                 f"1小时＝3600秒。用总秒数除以3600，取整后为{rounded}小时。"]
        cases.append(_case(stem_part, f"{target}对应{observed}", f"{target}步", "大数推算与取整",
                           f"约{rounded}小时", diagnosis, steps, "回到秒核对数量级，别用前一格取整后的小时放大。",
                           expression, rounded, "round"))
    return cases


def _simple_arithmetic(stem: str, original: str) -> list[dict]:
    """单步口算/圈答案：题干只有一个算式时独立计算，不依赖模型复核。"""
    cleaned = unicodedata.normalize("NFKC", stem).replace("−", "-")
    expressions = list(dict.fromkeys(re.findall(r"(\d+)\s*([+\-×÷*x/])\s*(\d+)", cleaned)))
    if len(expressions) != 1:
        return []
    left, op, right = expressions[0]
    op = {"x": "×", "*": "×", "/": "÷"}.get(op, op)
    expression = f"{left}{op}{right}"
    value = calculate_expression(expression)
    if value is None or value != value.to_integral_value():
        return []
    correct = str(int(value))
    observed_numbers = re.findall(r"\d+(?:\.\d+)?", unicodedata.normalize("NFKC", original or ""))
    if not observed_numbers:
        return []
    observed = observed_numbers[-1] if len(observed_numbers) == 1 else observed_numbers[0]
    matches = normalize_answer(observed) == normalize_answer(correct)
    inverse = {
        "+": f"{correct}-{right}={left}",
        "-": f"{correct}+{right}={left}",
        "×": f"{correct}÷{left}={right}",
        "÷": f"{correct}×{right}={left}",
    }.get(op, f"{left}{op}{right}={correct}")
    diagnosis = "" if matches else (
        f"学生写的是{observed}，而{left}{op}{right}={correct}。口算后要用逆运算回乘或回加检验：{inverse}。"
    )
    steps = [f"计算{left}{op}{right}，得{correct}。", f"用逆运算复核：{inverse}，确认结果是{correct}。"]
    check = f"用逆运算验算：{inverse}，并检查数位、进位和退位。"
    topic = {"+": "两位数加法口算", "-": "两位数减法口算", "×": "两三位数乘法口算", "÷": "两三位数除以一位数口算"}.get(op, "口算")
    return [_case(stem, observed, "", topic, correct, diagnosis, steps, check, expression, correct)]


def solve_recognized(stem: str, student_answer: str | None) -> list[dict]:
    if not student_answer:
        return []
    normalized_stem = unicodedata.normalize("NFKC", stem)
    normalized_answer = unicodedata.normalize("NFKC", student_answer)
    for solve in (_column_calculations, _simple_arithmetic, _minimum_reading_days, _scaled_walking_time):
        result = solve(normalized_stem, normalized_answer)
        if result:
            return result
    return []
