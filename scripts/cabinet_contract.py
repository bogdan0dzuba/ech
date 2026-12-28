#!/usr/bin/env python3
"""Сверка запросов кабинета с настоящим описанием API (docs/CABINET-CONTRACT.md).

  python3 scripts/dev_check.py --env -- python ../scripts/cabinet_contract.py

Запросы читает web/scripts/api-calls.mjs прямо из кода кабинета (нужен Node и npm ci в web/), описание API берется у
самого приложения (app/echo_api), а не из файла. Ошибка это запрос, который сервер отвергнет или прочитает не так:
нет такого адреса, не хватает обязательного поля, лишнее поле, значение не того вида. Ответы сервера не сверяются:
в описании API у них нет состава полей.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JSON_KINDS = {"string": "string", "number": "number", "integer": "number", "boolean": "boolean", "null": "null",
              "array": "array", "object": "object"}
# Расхождения, которые запросами не являются: (метод, адрес, начало замечания) -> почему так и должно быть.
# Лишняя запись тоже ошибка: исправили причину, строку надо убрать.
KNOWN = {
    ("PUT", "/api/admin/clients/{}/page-edit/permission", "такого адреса"):
        "согласие на правку сайта дает только клиент: у экрана сотрудника этой кнопки нет, а клиентский код общий",
    ("PUT", "/api/admin/clients/{}/page-merge/permission", "такого адреса"):
        "согласие на объединение страниц дает только клиент: у экрана сотрудника этой кнопки нет, а клиентский код общий",
    ("POST", "/api/admin/clients/{}/strategy-topics", "кабинет отправляет тело"):
        "маршрут читает тело сам (strategy.validate_topic_set), поэтому в описании API тела нет",
    ("GET", "/api/admin/audit", "параметр адреса «before»"):
        "номер записи журнала больше точного числа JavaScript, поэтому кабинет держит его строкой и возвращает как получил",
    ("GET", "/api/admin/clients/{}/asks.pdf", "обязательный параметр адреса «codes»"):
        "список пунктов собирается циклом; без единого пункта экран файл не запрашивает, а сервер ответил бы отказом",
    ("POST", "/api/admin/finance/imports", "кабинет отправляет файл"):
        "маршрут читает файл выписки сам (finance_routes), поэтому в описании API его нет",
}


LISTED = re.compile(r"\^\((?:\?:)?([\w-]+(?:\|[\w-]+)*)\)\$")


def allowed_values(option):
    """Перечень сервера: const, enum или pattern вида ^(a|b)$."""
    if "const" in option:
        return [option["const"]]
    listed = LISTED.fullmatch(option.get("pattern", ""))
    return listed[1].split("|") if listed else option.get("enum")


def segments(path):
    return path.strip("/").split("/")


def routes(paths, method, path):
    """Подходящие адресу кабинета маршруты в порядке подключения: сервер отвечает первым из них."""
    want = segments(path)
    return [template for template, methods in paths.items()
            if method.lower() in methods and len(segments(template)) == len(want)
            and all(h.startswith("{") or w == h for w, h in zip(want, segments(template)))]


def past_client():
    """Файлы кабинета, которые ходят в сеть мимо client.ts: их запросов сверка не видит."""
    src = ROOT / "web/src"
    return [str(p.relative_to(ROOT)) for p in sorted(src.rglob("*.ts*"))
            if p != src / "api/client.ts" and ".test." not in p.name
            and re.search(r"[\"'`}]/(api|auth)/|\bfetch\(|XMLHttpRequest|sendBeacon|EventSource|WebSocket", p.read_text(encoding="utf-8"))]


class Contract:
    def __init__(self, spec):
        self.paths = spec["paths"]
        self.schemas = spec.get("components", {}).get("schemas", {})

    def options(self, schema):
        """Варианты схемы без ссылок: anyOf и oneOf раскрыты."""
        while "$ref" in schema:
            schema = self.schemas[schema["$ref"].rsplit("/", 1)[1]]
        nested = schema.get("anyOf") or schema.get("oneOf")
        if nested:
            return [o for n in nested for o in self.options(n)]
        if len(schema.get("allOf", [])) == 1:
            return self.options(schema["allOf"][0])
        return [schema]

    def value(self, variants, schema, where):
        """Замечания к значению: каждый вариант из кабинета должен подойти хотя бы одному варианту сервера."""
        found, options = [], self.options(schema)
        for v in variants:
            if v["is"] == "any":
                if any(o.get("type") for o in options):
                    found.append(f"{where}: в кабинете тип any, сверить нечего")
                continue
            found += min((self.fits(v, o, where) for o in options), key=len)
        return list(dict.fromkeys(found))

    def fits(self, variant, option, where):
        kind = variant["is"]
        allowed = allowed_values(option)
        need = JSON_KINDS.get(option.get("type"))
        if need and need != kind:
            return [f"{where}: кабинет отправляет {kind}, сервер ждет {need}"]
        if allowed is not None:
            extra = [x for x in variant.get("only", []) if x not in allowed]
            if "only" not in variant:
                return [f"{where}: кабинет отправляет любое значение, сервер принимает только {allowed}"]
            return [f"{where}: значения {extra} сервер не принимает, только {allowed}"] if extra else []
        if kind == "array" and "items" in option:
            return self.value(variant["of"], option["items"], f"{where}[]")
        if kind == "object":
            return self.fields(variant, option, where)
        return []

    def fields(self, variant, option, where):
        known, sent = option.get("properties", {}), variant["fields"]
        rest, found = option.get("additionalProperties"), []
        for name in option.get("required", []):
            if name not in sent:
                found.append(f"{where}.{name}: обязательное поле не отправляется")
            elif not sent[name]["sure"]:
                found.append(f"{where}.{name}: обязательное поле отправляется не всегда")
        for name, field in sent.items():
            if name in known:
                found += self.value(field["as"], known[name], f"{where}.{name}")
            elif isinstance(rest, dict):
                found += self.value(field["as"], rest, f"{where}.{name}")
            elif rest is False or known and rest is not True:
                found.append(f"{where}.{name}: такого поля у сервера нет")
        if "rest" in variant and isinstance(rest, dict):
            found += self.value(variant["rest"], rest, f"{where}.*")
        elif "rest" in variant and known:
            found.append(f"{where}: кабинет отправляет поля с любыми именами, у сервера их перечень")
        return found

    def query(self, sent, operation):
        known = {p["name"]: p for p in operation.get("parameters", []) if p["in"] == "query"}
        found = [f"параметра адреса «{q['name']}» у сервера нет" for q in sent if q["name"] not in known]
        sure = {q["name"] for q in sent if q["sure"]}
        found += [f"обязательный параметр адреса «{n}» отправляется не всегда" for n, p in known.items() if p["required"] and n not in sure]
        for q in sent:
            for v in q["as"] if q["name"] in known else []:
                tries = [self.in_address(v, o) for o in self.options(known[q["name"]]["schema"]) if o.get("type") != "null"]
                if tries and all(tries):
                    found.append(f"параметр адреса «{q['name']}»: {tries[0]}")
        return list(dict.fromkeys(found))

    @staticmethod
    def in_address(variant, option):
        """В адресе все текст: число и да/нет подходят строке, а строка числу только готовым значением."""
        need, only = JSON_KINDS.get(option.get("type")), variant.get("only")
        allowed = allowed_values(option)
        if variant["is"] == "any":
            return "в кабинете тип any, сверить нечего"
        if variant["is"] == "null":
            return "в адресе окажется слово null"
        if allowed is not None:
            if only is None:
                return f"кабинет отправляет любое значение, сервер принимает только {allowed}"
            extra = [x for x in only if str(x) not in map(str, allowed)]
            return f"значения {extra} сервер не принимает, только {allowed}" if extra else None
        if need not in ("number", "boolean") or variant["is"] == need:
            return None
        form = r"-?\d+" if option["type"] == "integer" else r"-?\d+(\.\d+)?" if need == "number" else "true|false"
        if only is not None and all(re.fullmatch(form, str(x)) for x in only):
            return None
        return f"кабинет отправляет {only or variant['is']}, сервер ждет {need}"

    def request(self, call):
        """Замечания к одному запросу кабинета."""
        fit = routes(self.paths, call["method"], call["path"])
        if not fit:
            return ["такого адреса с этим методом на сервере нет"]
        template, operation = fit[0], self.paths[fit[0]][call["method"].lower()]
        found = self.query(call["query"], operation)
        exact = min(fit, key=lambda t: t.count("{"))
        if exact.count("{") < template.count("{"):
            found.append(f"до маршрута {exact} запрос не дойдет: раньше подключен {template}")
        for given, param in zip(segments(call["path"]), segments(template)):
            if param.startswith("{") and "{}" not in given:
                schema = next(p["schema"] for p in operation["parameters"] if p["in"] == "path" and p["name"] == param[1:-1].split(":")[0])
                if any(allowed_values(o) for o in self.options(schema)):
                    found += self.value([{"is": "string", "only": [given]}], schema, f"адрес, {param}")
                elif exact == template:
                    found.append(f"раздела «{given}» на сервере нет: запрос попадет в {template}")
        body = operation.get("requestBody")
        if call.get("file"):
            if not body or "application/json" in body["content"]:
                found.append("кабинет отправляет файл, а маршрут его не описывает")
        elif call["body"] is None:
            if body and body.get("required"):
                found.append("сервер ждет тело запроса, а кабинет его не отправляет")
        elif not body:
            if any(v["is"] != "object" or v["fields"] or "rest" in v for v in call["body"]):
                found.append("кабинет отправляет тело, а маршрут его не описывает")
        else:
            found += self.value(call["body"], body["content"]["application/json"]["schema"], "тело")
        return found


def compare(spec, read, known=None):
    """Строки замечаний: номер строки client.ts, запрос, что не так."""
    contract, out, known = Contract(spec), [], KNOWN if known is None else known
    for u in read["unread"]:
        out.append(f"client.ts:{u['line']}: запрос не прочитан: {u['why']}")
    unused = set(known)
    for call in read["calls"]:
        for problem in contract.request(call):
            excuse = next((k for k in known if k[:2] == (call["method"], call["path"]) and problem.startswith(k[2])), None)
            if excuse:
                unused.discard(excuse)
            else:
                out.append(f"client.ts:{call['line']}: {call['method']} {call['path']}: {problem}")
    out += [f"cabinet_contract.py: запись KNOWN больше не нужна: {method} {path}" for method, path, _ in sorted(unused)]
    return list(dict.fromkeys(out))


def main():
    sys.path.insert(0, str(ROOT / "app"))
    from echo_api.main import app

    done = subprocess.run(["node", str(ROOT / "web/scripts/api-calls.mjs")], capture_output=True, text=True, timeout=120)
    if done.returncode:
        sys.exit(f"Запросы кабинета не прочитаны:\n{done.stderr[-3000:]}")
    read = json.loads(done.stdout)
    found = compare(app.openapi(), read)
    found += [f"{path}: запрос мимо web/src/api/client.ts, сверка его не видит" for path in past_client()]
    print("\n".join(found))
    places = len({c["line"] for c in read["calls"]})
    if found:
        print("Что делать: docs/CABINET-CONTRACT.md, раздел «Если сверка упала»")
    print(f"Запросов в кабинете: {places}, с замечаниями: {len({f.split(': ', 1)[0] for f in found})}")
    return 1 if found or not places else 0


if __name__ == "__main__":
    sys.exit(main())
