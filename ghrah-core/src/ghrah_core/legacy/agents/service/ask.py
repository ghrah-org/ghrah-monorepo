"""独立 Ask 工具的问题与结构化答复。"""

from ghrah_core.legacy.ability.records import JsonValue, ToolRef
from ghrah_core.legacy.errors import CoreError
from ghrah_core.legacy.validation import text_value

ASK = ToolRef("ghrah.human_input", "0.1.0", "ask")
ASK_KIND = "ask"


def check_questions(questions: list[dict]) -> None:
    """补充工具 Schema 无法表达的标识唯一性和空白校验。"""
    if len({question["id"] for question in questions}) != len(questions):
        raise CoreError("INVALID_ARGUMENT", "问题标识重复")
    for question in questions:
        text_value(question["prompt"], "问题", max_length=320)
        if question["kind"] == "choice":
            options = question["options"]
            if len({option["value"] for option in options}) != len(options):
                raise CoreError("INVALID_ARGUMENT", "选项标识重复")
            for option in options:
                text_value(option["label"], "选项名称", max_length=80)


def ask_answers(prompt: dict, answers: object) -> list[dict[str, JsonValue]]:
    """按原问题和选项的顺序规范化答复，拒绝遗漏或额外字段。"""
    questions = prompt["questions"]
    if not isinstance(answers, list) or len(questions) != len(answers):
        raise CoreError("INVALID_ARGUMENT", "请回答每个问题")
    by_id = {}
    for answer in answers:
        if not isinstance(answer, dict) or not isinstance(answer.get("id"), str):
            raise CoreError("INVALID_ARGUMENT", "答案缺少问题标识")
        by_id[answer["id"]] = answer
    if by_id.keys() != {question["id"] for question in questions}:
        raise CoreError("INVALID_ARGUMENT", "问题标识不匹配")
    return [_answer(question, by_id[question["id"]]) for question in questions]


def _answer(question: dict, answer: dict) -> dict[str, JsonValue]:
    if question["kind"] == "text":
        if answer.keys() != {"id", "text"}:
            raise CoreError("INVALID_ARGUMENT", "该问题需要文本答复")
        text_value(answer["text"], "答复", max_length=512)
        return answer
    if answer.keys() - {"id", "selected", "other"}:
        raise CoreError("INVALID_ARGUMENT", "该问题需要选项答复")
    selected = answer.get("selected")
    if not isinstance(selected, list) or not all(isinstance(value, str) for value in selected):
        raise CoreError("INVALID_ARGUMENT", "选项答复无效")
    values = [option["value"] for option in question["options"]]
    distinct = set(selected)
    if len(distinct) != len(selected) or not distinct <= set(values):
        raise CoreError("INVALID_ARGUMENT", "选项不存在或重复")
    has_other = "other" in answer
    if has_other:
        if not question.get("allow_other"):
            raise CoreError("INVALID_ARGUMENT", "该问题不接受自由填写")
        text_value(answer["other"], "自由填写", max_length=512)
    count = len(selected) + has_other
    if not count or (count > 1 and not question.get("multiple")):
        raise CoreError("INVALID_ARGUMENT", "请选择有效数量的答案")
    return {**answer, "selected": [value for value in values if value in distinct]}
