"""Контракт повторной доработки статьи (Issue #1120).

Вызывающий получает current из действующего согласованного плана и проверенного
кандидата, verified — из независимой проверки именно этого содержимого. Текст PR
не является доказательством. Функция не запускает автора и не хранит счетчик.

Пределы. Автору передаются только коды из GUIDANCE; любой другой код отклоняет весь
запрос (invalid_codes), замечания редактора по содержанию этим путем не идут. Путь
статьи сверяется с проверенной версией, а номер и дату нового задания сверяет
editorial_gate.revision_request. К очереди модуль не подключен (решение 948, п. 2:
после отказа следующий запуск пишет тему заново).
"""
import copy
import re

MAX_REVISIONS = 2

# Только фиксированные подсказки. Сообщения проверяющего и PR не копируются.
GUIDANCE = {
    "front-matter": "Проверьте обязательные поля и формат начала статьи.",
    "link-scheme": "Исправьте недопустимую схему ссылки.",
    "variant-missing": "Подготовьте требуемый вариант для канала.",
    "no-source-phrase": "Проверьте утверждение и его источник по брифу.",
    "link-contact": "Проверьте допустимость контактной ссылки.",
}


def _sha(value, size):
    return isinstance(value, str) and bool(re.fullmatch(rf"[0-9a-f]{{{size}}}", value))


def feedback(current, review, verified, attempts):
    """Вернуть фиксированные подсказки или отказ ValueError.

    current и verified формирует доверенный вызывающий после проверки текущего
    плана и повторного запуска проверки файла. review содержит только ссылки на
    коды из PR. attempts берется из устойчивого счетчика вызывающего.
    """
    if type(attempts) is not int or not 0 <= attempts < MAX_REVISIONS:
        raise ValueError("retry_limit")
    fields = ("client", "article", "plan_sha", "brief_sha", "content_sha", "head_sha")
    if not isinstance(current, dict) or not isinstance(review, dict) or not isinstance(verified, dict):
        raise ValueError("invalid")  # noqa: TRY004 - единый отказ контракта
    if set(current) != set(fields) or set(review) != set(fields) | {"codes"} or set(verified) != set(fields) | {"codes"}:
        raise ValueError("invalid")
    if (not isinstance(current["client"], str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", current["client"])
            or not isinstance(current["article"], str)
            or not re.fullmatch(r"content/" + re.escape(current["client"]) + r"/20[0-9]{2}-(?:0[1-9]|1[0-2])/[a-z0-9-]+\.md",
                                current["article"])
            or not all(_sha(current[k], 64) for k in ("plan_sha", "brief_sha", "content_sha"))
            or not _sha(current["head_sha"], 40)):
        raise ValueError("invalid")
    if any(review[k] != current[k] or verified[k] != current[k] for k in fields):
        raise ValueError("stale")
    for codes in (review["codes"], verified["codes"]):
        if (not isinstance(codes, list) or not codes or any(not isinstance(c, str) or c not in GUIDANCE for c in codes)
                or len(set(codes)) != len(codes)):
            raise ValueError("invalid_codes")
    if not set(review["codes"]) <= set(verified["codes"]):
        raise ValueError("unverified")
    return [GUIDANCE[c] for c in sorted(review["codes"])]


def prepare_revision(prepare, digest, current, review, verified, attempts, *args, **kwargs):
    """Обертка штатного prepare. Контекст допуска и счетчик получает доверенный вызывающий."""
    hints = feedback(current, review, verified, attempts)
    task = copy.deepcopy(prepare(*args, **kwargs))  # повторный вызов с тем же объектом не добавит подсказки дважды
    if task.get("client") != current["client"] or task.get("brief_sha") != current["brief_sha"][:12]:
        raise ValueError("stale")
    name = current["article"].rsplit("/", 1)[-1]
    match = re.fullmatch(r"[0-9]+-([a-z0-9-]+)\.md", name)
    if not match:
        raise ValueError("invalid")
    targets = [t for t in task.get("topics", []) if t.get("slug") == match.group(1)]
    if len(targets) != 1:
        raise ValueError("no_topic")
    messages = targets[0].get("messages", [])
    users = [m for m in messages if m.get("role") == "user"]
    if len(users) != 1 or not isinstance(users[0].get("content"), str):
        raise ValueError("invalid")
    users[0]["content"] += "\nПроверенные замечания к предыдущей версии:\n" + "\n".join(hints)
    task["digest"] = digest(task)
    return task
