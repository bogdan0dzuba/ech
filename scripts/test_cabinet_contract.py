"""Сверка запросов кабинета с описанием API: python -m unittest test_cabinet_contract (каталог scripts, нужен npm ci в web/)."""
import json
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import cabinet_contract as cc

READER = cc.ROOT / "web/scripts/api-calls.mjs"
CLIENT = """
type Kind = "approve" | "reject";
interface Row { id: string; note?: string; tags: string[]; at: { day: number } | null }
export function query(base: Record<string, string>, period: "28" | "90", scope?: string): string {
  const q = new URLSearchParams({ ...base, period });
  if (scope) q.set("scope", scope);
  return q.toString();
}
declare function fill(q: URLSearchParams): void;
declare function ledgerQuery(filters: Record<string, string | undefined>): string;
const seen = (path: string, expected?: string): string => (expected ? `${path}?expected=${encodeURIComponent(expected)}` : path);
export function create(origin: string) {
  async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
    return (await fetch(`${origin}${path}`, { method, body: JSON.stringify(body) })).json() as Promise<T>;
  }
  const must = async <T>(method: string, path: string, body?: unknown) => call<T>(method, path, body);
  SETUP
  return {
    LINES
    link: `${origin}/api/plugin.zip`,
  };
}
"""


def read(*lines, setup=""):
    """Что разборщик прочитал из строк, вписанных в маленький клиент API."""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "client.ts").write_text(CLIENT.replace("LINES", "\n    ".join(lines)).replace("SETUP", setup), encoding="utf-8")
        (Path(d) / "tsconfig.json").write_text(json.dumps({"compilerOptions": {
            "strict": True, "noEmit": True, "target": "ES2022", "lib": ["ES2022", "DOM"], "types": []}, "files": ["client.ts"]}))
        run = subprocess.run(["node", str(READER), f"{d}/client.ts", f"{d}/tsconfig.json"], capture_output=True, text=True, timeout=60)
    if run.returncode:
        raise AssertionError(run.stderr)
    return json.loads(run.stdout)


def asked(*lines, setup=""):
    """Запросы строк без общей ссылки link: метод, адрес, параметры адреса."""
    got = read(*lines, setup=setup)
    if got["unread"]:
        raise AssertionError(got["unread"])
    return [(c["method"], c["path"], [q["name"] + ("" if q["sure"] else "~") for q in c["query"]]) for c in got["calls"][:-1]]


class ReaderTests(unittest.TestCase):
    def test_path_forms(self):
        self.assertEqual(asked(
            'a: (id: string) => must("GET", `/api/x/${encodeURIComponent(id)}/y`),',
            'b: (id: string) => must("GET", "/api/x/" + encodeURIComponent(id)),',
            'c: (id: string, kind: Kind) => must("POST", `/api/x/${id}/${kind}`),',
        ), [("GET", "/api/x/{}/y", []), ("GET", "/api/x/{}", []), ("POST", "/api/x/{}/approve", []), ("POST", "/api/x/{}/reject", [])])

    def test_same_condition_decides_once(self):
        self.assertEqual(asked('a: (id?: string) => must(id ? "PUT" : "POST", id ? "/api/x/" + encodeURIComponent(id) : "/api/x"),'),
                         [("PUT", "/api/x/{}", []), ("POST", "/api/x", [])])

    def test_wrapper_is_read_per_call(self):
        got = read('a: () => send("PUT", "/api/one", { a: 1 }),', 'b: () => send("POST", "/api/two"),',
                   setup='const send = (method: "POST" | "PUT", path: string, body?: unknown) => must(method, path, body);')
        self.assertEqual(got["unread"], [])
        self.assertEqual([(c["method"], c["path"], c["body"] and list(c["body"][0]["fields"])) for c in got["calls"][:-1]],
                         [("PUT", "/api/one", ["a"]), ("POST", "/api/two", None)])
        self.assertEqual(len(read(setup='const send = (method: string, path: string) => must(method, path);')["unread"]), 1)

    def test_query_values(self):
        got = read('a: (n: number, on: boolean, p: "28" | "90") => { const q = new URLSearchParams({ n: String(n), p }); q.set("on", String(on)); return must("GET", `/api/x?${q}&days=30&w=${n}d`); },',
                   'b: (id: string) => must("GET", `/api/x?${new URLSearchParams({ id })}`),')
        self.assertEqual([{q["name"]: q["as"] for q in c["query"]} for c in got["calls"][:-1]], [
            {"n": [{"is": "number"}], "p": [{"is": "string", "only": ["28", "90"]}], "on": [{"is": "boolean", "only": [False, True]}], "days": [{"is": "string", "only": ["30"]}],
             "w": [{"is": "string"}]},
            {"id": [{"is": "string"}]}])

    def test_query_from_entries_and_empty(self):
        got = read('a: (f: { on?: Kind; n?: number | null }) => { const q = new URLSearchParams(); for (const [k, v] of Object.entries(f)) if (v) q.set(k, String(v)); return must("GET", `/api/x?${q}`); },',
                   'b: (n?: number) => must("GET", `/api/x?${new URLSearchParams({ n: String(n) })}`),')
        self.assertEqual([c["query"] for c in got["calls"][:-1]], [
            [{"name": "on", "sure": False, "as": [{"is": "string", "only": ["approve", "reject"]}]}, {"name": "n", "sure": False, "as": [{"is": "number"}]}],
            [{"name": "n", "sure": True, "as": [{"is": "null"}, {"is": "number"}]}]])

    def test_chosen_value_decides_body(self):
        got = read('a: (kind: Kind) => must("POST", `/api/x/${kind}`, kind === "approve" ? { sha: "1" } : undefined),')["calls"][:-1]
        self.assertEqual([(c["path"], c["body"] and list(c["body"][0]["fields"])) for c in got], [("/api/x/approve", ["sha"]), ("/api/x/reject", None)])

    def test_helpers_and_shared_base(self):
        self.assertEqual(asked('a: (e?: string) => must("DELETE", seen("/api/x", e)),', '...shared("/api/one"),', '...shared("/api/two"),',
                               setup='const shared = (base: string) => ({ read: () => must("GET", base) });'),
                         [("GET", "/api/one", []), ("GET", "/api/two", []), ("DELETE", "/api/x", ["expected"]), ("DELETE", "/api/x", [])])

    def test_query_names(self):
        self.assertEqual(asked(
            'a: (p: "28" | "90") => must("GET", `/api/x?${query({}, p)}`),',
            'b: (p: "28" | "90", s: string) => must("GET", `/api/x?${query({ source: s }, p, s)}`),',
            'c: (f: { q?: string; due?: string }) => { const q = new URLSearchParams(); for (const [k, v] of Object.entries(f)) if (v) q.set(k, v); return must("GET", `/api/x?${q}`); },',
            'e: (s: string, r?: { to: string }) => must("GET", `/api/x${ledgerQuery({ source: s, to: r?.to })}`),',
            'd: (s: string) => { const q = new URLSearchParams(); q.set("s", s); return must("GET", "/api/x?" + q.toString()); },',
        ), [("GET", "/api/x", ["period"]), ("GET", "/api/x", ["source", "period", "scope~"]),
            ("GET", "/api/x", ["q~", "due~"]), ("GET", "/api/x", ["source", "to~"]), ("GET", "/api/x", ["s"])])

    def test_body_shape(self):
        body = read('a: (row: Row) => must("POST", "/api/x", { ...row, mode: "on" }),')["calls"][0]["body"]
        self.assertEqual(body, [{"is": "object", "fields": {
            "mode": {"sure": True, "as": [{"is": "string", "only": ["on"]}]},
            "id": {"sure": True, "as": [{"is": "string"}]},
            "note": {"sure": False, "as": [{"is": "string"}]},
            "tags": {"sure": True, "as": [{"is": "array", "of": [{"is": "string"}]}]},
            "at": {"sure": True, "as": [{"is": "null"}, {"is": "object", "fields": {"day": {"sure": True, "as": [{"is": "number"}]}}}]},
        }}])

    def test_body_from_const(self):
        got = read('a: (on: boolean) => { const body = on ? { mode: "on" } : undefined; return must("POST", "/api/x", body); },')["calls"][:-1]
        self.assertEqual([c["body"] and c["body"][0]["fields"]["mode"]["as"] for c in got], [[{"is": "string", "only": ["on"]}], None])

    def test_link_past_call(self):
        self.assertEqual([(c["method"], c["path"]) for c in read()["calls"]], [("GET", "/api/plugin.zip")])

    def test_not_understood_is_reported(self):
        for line in ('a: (id: string, more: string) => must("GET", `/api/x/${id}${more}`),', 'a: (id: string) => must("GET", `/api/x/${id}-old`),',
                     'a: () => origin + "/api/old.zip",', 'a: (s: string) => { const q = new URLSearchParams({ s }); q.delete("s"); return must("GET", `/api/x?${q}`); },',
                     'a: () => fetch(`${origin}${"/api/x"}`, { method: "POST" }),', 'a: () => must.call(null, "GET", "/api/x"),', 'a: () => (must as (...a: string[]) => unknown)("GET", "/api/x"),',
                     'a: (s: string) => { const q = new URLSearchParams({ s }); fill(q); return must("GET", `/api/x?${q}`); },',
                     'a: (s: string) => { const q = new URLSearchParams({ s }); const p = q; p.set("b", "1"); return must("GET", `/api/x?${q}`); },',
                     'a: (row: Row) => { const { id: path } = row; return must("GET", path); },',
                     'a: (path: string) => must("GET", path),', 'a: (m: string) => must(m, "/api/x"),', 'a: () => [1].map(() => must),',
                     'a: (q: Record<string, string>) => must("GET", `/api/x?${new URLSearchParams(q)}`),',
                     'a: (k: string) => { const q = new URLSearchParams(); q.set(k, "1"); return must("GET", `/api/x?${q}`); },'):
            self.assertEqual(len(read(line)["unread"]), 1, line)


def spec(method="post", path="/api/x/{id}", **operation):
    params = [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}] if "{id}" in path else []
    operation["parameters"] = params + operation.get("parameters", [])
    return {"paths": {path: {method: operation}}, "components": {"schemas": {
        "Kind": {"enum": ["a", "b"], "type": "string"},
        "In": {"type": "object", "additionalProperties": False, "required": ["kind"],
               "properties": {"kind": {"$ref": "#/components/schemas/Kind"}, "day": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                              "ids": {"type": "array", "items": {"type": "string"}}}}}}}


BODY = {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/In"}}}}


def sent(**fields):
    return [{"is": "object", "fields": {k: {"sure": True, "as": v if isinstance(v, list) else [v]} for k, v in fields.items()}}]


class CompareTests(unittest.TestCase):
    def problems(self, api, method="POST", path="/api/x/{}", query=(), body=None, known=None, **more):
        call = {"line": 7, "method": method, "path": path, "query": list(query), "body": body, **more}
        return [p.split(": ", 2)[2] for p in cc.compare(api, {"calls": [call], "unread": []}, {} if known is None else known)]

    def body(self, body):
        return self.problems(spec(requestBody=BODY), body=body)

    def test_good_request(self):
        kind = {"is": "string", "only": ["a"]}
        self.assertEqual(self.body(sent(kind=kind)), [])
        self.assertEqual(self.body(sent(kind=kind, day=[{"is": "number"}, {"is": "null"}], ids={"is": "array", "of": [{"is": "string"}]})), [])

    def test_no_route(self):
        missing = ["такого адреса с этим методом на сервере нет"]
        self.assertEqual(self.problems(spec(), path="/api/y/{}"), missing)
        self.assertEqual(self.problems(spec(), method="PUT"), missing)
        self.assertEqual(self.problems(spec(), path="/api/x/{}/more"), missing)
        self.assertEqual(self.problems(spec(path="/api/x/list"), path="/api/x/{}"), missing)

    def test_route_taken_by_earlier_one(self):
        api = spec()
        api["paths"]["/api/x/list"] = {"post": {}}
        self.assertEqual(self.problems(api, path="/api/x/list"), ["до маршрута /api/x/list запрос не дойдет: раньше подключен /api/x/{id}"])
        api["paths"] = dict(reversed(api["paths"].items()))
        self.assertEqual(self.problems(api, path="/api/x/list"), [])

    def test_body_fields(self):
        kind = {"is": "string", "only": ["a"]}
        self.assertEqual(self.body(sent()), ["тело.kind: обязательное поле не отправляется"])
        self.assertEqual(self.body([{"is": "object", "fields": {"kind": {"sure": False, "as": [kind]}}}]), ["тело.kind: обязательное поле отправляется не всегда"])
        self.assertEqual(self.body(sent(kind=kind, extra={"is": "string"})), ["тело.extra: такого поля у сервера нет"])
        self.assertEqual(self.body(sent(kind=kind, day={"is": "string"})), ["тело.day: кабинет отправляет string, сервер ждет number"])
        self.assertEqual(self.body(sent(kind=kind, ids={"is": "array", "of": [{"is": "number"}]})), ["тело.ids[]: кабинет отправляет number, сервер ждет string"])
        self.assertEqual(self.body(sent(kind=[kind, {"is": "null"}])), ["тело.kind: кабинет отправляет null, сервер ждет string"])
        self.assertEqual(self.body(sent(kind={"is": "string", "only": ["a", "c"]})), ["тело.kind: значения ['c'] сервер не принимает, только ['a', 'b']"])
        self.assertEqual(self.body(sent(kind={"is": "string"})), ["тело.kind: кабинет отправляет любое значение, сервер принимает только ['a', 'b']"])
        self.assertEqual(self.body(sent(kind={"is": "any"})), ["тело.kind: в кабинете тип any, сверить нечего"])
        self.assertEqual(self.body([{**sent(kind=kind)[0], "rest": [{"is": "any"}]}]), ["тело: кабинет отправляет поля с любыми именами, у сервера их перечень"])

    def test_listed_by_pattern(self):
        schema = {"type": "object", "properties": {"dir": {"type": "string", "pattern": "^(asc|desc)$"}, "code": {"type": "string", "pattern": "^[a-z]+$"}}}
        api = spec(requestBody={"content": {"application/json": {"schema": schema}}})
        up = {"is": "string", "only": ["up"]}
        self.assertEqual(self.problems(api, body=sent(dir=up, code=up)), ["тело.dir: значения ['up'] сервер не принимает, только ['asc', 'desc']"])

    def test_body_presence(self):
        self.assertEqual(self.body(None), ["сервер ждет тело запроса, а кабинет его не отправляет"])
        self.assertEqual(self.problems(spec(requestBody={**BODY, "required": False})), [])
        self.assertEqual(self.problems(spec(), body=sent(a={"is": "string"})), ["кабинет отправляет тело, а маршрут его не описывает"])
        self.assertEqual(self.problems(spec(), body=sent()), [])
        blob = {"required": True, "content": {"text/csv": {"schema": {"type": "string"}}}}
        self.assertEqual(self.problems(spec(requestBody=blob), file=True), [])
        for api in (spec(), spec(requestBody=BODY)):
            self.assertEqual(self.problems(api, file=True), ["кабинет отправляет файл, а маршрут его не описывает"])
        empty = {"required": True, "content": {"application/json": {"schema": {"type": "object", "additionalProperties": False}}}}
        self.assertEqual(self.problems(spec(requestBody=empty), body=sent(a={"is": "string"})), ["тело.a: такого поля у сервера нет"])

    def test_path_value(self):
        api = spec()
        api["paths"]["/api/x/{id}"]["post"]["parameters"][0]["schema"] = {"enum": ["pause"], "type": "string"}
        self.assertEqual(self.problems(api, path="/api/x/pause"), [])
        self.assertEqual(self.problems(api, path="/api/x/stop"), ["адрес, {id}: значения ['stop'] сервер не принимает, только ['pause']"])
        # маршрут /api/x/list убрали: запрос не должен молча лечь на соседний /api/x/{id}
        self.assertEqual(self.problems(spec(), path="/api/x/list"), ["раздела «list» на сервере нет: запрос попадет в /api/x/{id}"])

    def test_query(self):
        def q(name, sure=True, value=None, kind="string"):
            return {"name": name, "sure": sure, "as": [{"is": kind, **({"only": [value]} if value is not None else {})}]}

        api = spec(parameters=[{"name": "kind", "in": "query", "required": True, "schema": {"enum": ["a"], "type": "string"}},
                               {"name": "n", "in": "query", "required": False, "schema": {"type": "integer"}}])
        self.assertEqual(self.problems(api, query=[q("kind", value="a"), q("n", False, kind="number")]), [])
        self.assertEqual(self.problems(api, query=[q("kind", False, "a")]), ["обязательный параметр адреса «kind» отправляется не всегда"])
        self.assertEqual(self.problems(api, query=[q("kind", value="a"), q("page")]), ["параметра адреса «page» у сервера нет"])
        self.assertEqual(self.problems(api, query=[q("kind", value="z")]), ["параметр адреса «kind»: значения ['z'] сервер не принимает, только ['a']"])
        self.assertEqual(self.problems(api, query=[q("kind")]), ["параметр адреса «kind»: кабинет отправляет любое значение, сервер принимает только ['a']"])
        for schema, good, bad in (({"type": "integer"}, "30", "1.5"), ({"type": "number"}, "1.5", "abc"), ({"type": "boolean"}, "true", "yes-please"),
                                  ({"anyOf": [{"type": "integer"}, {"type": "null"}]}, "7", "x"), ({"const": "on", "type": "string"}, "on", "off"),
                                  ({"type": "string", "pattern": "^(asc|desc)$"}, "asc", "up")):
            api = spec(parameters=[{"name": "n", "in": "query", "required": False, "schema": schema}])
            self.assertEqual(self.problems(api, query=[q("n", value=good)]), [], schema)
            self.assertEqual(len(self.problems(api, query=[q("n", value=bad)])), 1, schema)
            self.assertEqual(len(self.problems(api, query=[q("n")])), 1, schema)
        api = spec(parameters=[{"name": "n", "in": "query", "required": False, "schema": {"type": "string"}}])
        self.assertEqual(self.problems(api, query=[q("n", kind="number")]), [])  # в адресе все текст
        self.assertEqual(self.problems(api, query=[q("n", kind="any")]), ["параметр адреса «n»: в кабинете тип any, сверить нечего"])
        self.assertEqual(self.problems(api, query=[q("n", kind="null")]), ["параметр адреса «n»: в адресе окажется слово null"])

    def test_known_exception(self):
        known = {("PUT", "/api/x/{}", "такого адреса"): "причина"}
        self.assertEqual(self.problems(spec(), method="PUT", known=known), [])
        other = cc.compare(spec("put"), {"calls": [{"line": 7, "method": "PUT", "path": "/api/x/{}", "query": [], "body": sent(a={"is": "string"})}], "unread": []}, known)
        self.assertEqual([p.split(": ", 2)[2] for p in other[:1]], ["кабинет отправляет тело, а маршрут его не описывает"])
        self.assertEqual(cc.compare(spec(), {"calls": [], "unread": []}, known), ["cabinet_contract.py: запись KNOWN больше не нужна: PUT /api/x/{}"])

    def test_unread_is_a_problem(self):
        self.assertEqual(cc.compare(spec(), {"calls": [], "unread": [{"line": 3, "why": "адрес"}]}, {}), ["client.ts:3: запрос не прочитан: адрес"])

    def test_exit_code(self):
        call = {"line": 7, "method": "POST", "path": "/api/x/{}", "query": [], "body": None}
        app = types.SimpleNamespace(app=types.SimpleNamespace(openapi=spec))
        for calls, code in (([call], 0), ([{**call, "path": "/api/y"}], 1), ([], 1)):
            answer = subprocess.CompletedProcess([], 0, json.dumps({"calls": calls, "unread": []}), "")
            with mock.patch.dict("sys.modules", {"echo_api": types.ModuleType("echo_api"), "echo_api.main": app}), \
                    mock.patch.object(cc, "KNOWN", {}), mock.patch.object(cc.subprocess, "run", return_value=answer), mock.patch("builtins.print"):
                self.assertEqual(cc.main(), code, calls)

    def test_nothing_past_client(self):
        self.assertEqual(cc.past_client(), [])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cc, "ROOT", Path(d)):
            (Path(d) / "web/src/api").mkdir(parents=True)
            for name, text in (("a.ts", "`${origin}/api/nope`"), ("b.tsx", 'href="/auth/x"'), ("c.ts", "fetch(url)"), ("d.ts", "разбор /api/x в тексте"),
                               ("e.test.ts", '"/api/x"'), ("api/client.ts", '"/api/x"')):
                (Path(d) / "web/src" / name).write_text(text, encoding="utf-8")
            self.assertEqual(cc.past_client(), ["web/src/a.ts", "web/src/b.tsx", "web/src/c.ts"])


if __name__ == "__main__":
    unittest.main()
