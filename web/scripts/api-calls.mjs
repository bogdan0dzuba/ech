#!/usr/bin/env node
/**
 * Все запросы кабинета к серверу, прочитанные из src/api/client.ts самим TypeScript: метод, адрес, параметры адреса и
 * тип тела. Список сверяет с настоящим описанием API scripts/cabinet_contract.py (docs/CABINET-CONTRACT.md).
 *
 *   node scripts/api-calls.mjs [файл tsconfig]    JSON в stdout; без аргументов сам кабинет
 *
 * Адрес вычисляется по коду: подстановка в адресе становится {}, перечень строк ("approve" | "decline") раскрывается в
 * отдельные адреса. Чего скрипт прочитать не смог, то он не пропускает, а кладет в unread: сверка на этом падает.
 */
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { API, IndexKind, SymbolFlags, TypeFlags as T } from "typescript/sync";
import { SyntaxKind as K } from "typescript/ast";

const WEB = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const SENDERS = new Set(["call", "must", "raw"]);
const METHODS = new Set(["GET", "POST", "PUT", "PATCH", "DELETE"]);
// Подстановка: значение известно только при работе. В тексте это {номер}, под номером лежит его вид (Reader.holes)
const HOLE = /\{(\d+)\}/;
const HOLES = /\{\d+\}/g;
const MAYBE = "~"; // после имени параметра адреса: отправляется не всегда
const QUERY_HELPERS = new Set(["ledgerQuery"]); // src/api/ledger.ts: «?имя=значение» из полей своих объектов, пустые не шлет
const DEEP = 8; // вложенность типа тела: глубже сверка не идет

class Unread extends Error {}

export function readCalls(file, config) {
  const api = new API({ cwd: WEB });
  try {
    const snapshot = api.createSnapshot({ openProjects: [config] });
    const project = snapshot.getProjects().find((p) => p.program.getSourceFile(file));
    if (!project) throw new Error(`TypeScript не открыл ${file}`);
    return new Reader(project.program.getSourceFile(file), project.checker).read();
  } finally {
    api.close();
  }
}

/** Варианты значения: text и условия when, при которых оно такое. Несовместимые условия вместе не встречаются. */
const one = (text, when = {}) => [{ text, when }];

function together(a, b) {
  const all = { ...a, ...b };
  for (const k of Object.keys(b)) if (k in a && a[k] !== b[k]) return null;
  // kind === "approve" при уже выбранном kind
  for (const [k, v] of Object.entries(all)) {
    const m = /^(.+) === "([^"]*)"$/.exec(k);
    if (m && m[1] in all && (all[m[1]] === m[2]) !== v) return null;
  }
  return all;
}

function join(parts) {
  let out = one("");
  for (const variants of parts) {
    out = out.flatMap((x) => variants.flatMap((y) => {
      const when = together(x.when, y.when);
      return when ? [{ text: x.text + y.text, when }] : [];
    }));
  }
  return out;
}

class Reader {
  constructor(source, checker) {
    this.source = source;
    this.checker = checker;
    this.calls = [];
    this.nodes = [];
    this.holes = [];
    const walk = (n) => {
      this.nodes.push(n);
      if (n.kind === K.CallExpression) this.calls.push(n);
      n.forEachChild((c) => void walk(c));
    };
    walk(source);
  }

  read() {
    const calls = [], unread = [];
    for (const c of this.calls) {
      if (!this.isSender(c.expression)) continue;
      const line = this.line(c);
      try {
        calls.push(...this.request(c, line));
      } catch (e) {
        if (!(e instanceof Unread)) throw e;
        unread.push({ line, why: e.message });
      }
    }
    for (const n of this.nodes) {
      if (n.kind === K.TemplateExpression) calls.push(...this.link(n));
      if (n.kind === K.BinaryExpression && n.operatorToken.kind === K.PlusToken && this.text(n.left) === "origin") unread.push({ line: this.line(n), why: "ссылка на API склеена через +, нужен шаблон" });
      const called = n.parent?.kind === K.CallExpression && n.parent.expression === n;
      if (this.isSender(n) && !called && n.parent.name !== n) unread.push({ line: this.line(n), why: `${n.text} использован не прямым вызовом` });
      // в сеть ходят только call и raw; сама передача fetchFn новому клиенту запросом не является
      if (n.kind === K.Identifier && /^fetch(Fn)?$/.test(n.text) && called && !this.senderAround(n) && !this.defaultFetch(n)) unread.push({ line: this.line(n), why: `${n.text} вызван мимо call и raw` });
    }
    return { calls, unread };
  }

  /** fetchFn = (...a) => fetch(...a): значение параметра по умолчанию, а не запрос. */
  defaultFetch(node) {
    for (let n = node.parent; n; n = n.parent) if (n.kind === K.Parameter) return true;
    return false;
  }

  hole(shape) {
    return `{${this.holes.push(shape) - 1}}`;
  }

  /** `${origin}/api/...` мимо call и raw: ссылка, которую открывает браузер. */
  link(node) {
    const [first] = node.templateSpans;
    if (node.head.text || this.text(first.expression) !== "origin" || !first.literal.text.startsWith("/")) return [];
    if (node.templateSpans.length > 1) throw new Error(`строка ${this.line(node)}: ссылка на API с подстановкой не разбирается`);
    return [{ line: this.line(node), method: "GET", path: first.literal.text, query: [], body: null }];
  }

  /** Имя call, must или raw, которое здесь означает именно функцию запроса, а не местную переменную. */
  isSender(n) {
    if (n.kind !== K.Identifier || !SENDERS.has(n.text)) return false;
    const d = this.declared(n);
    return d?.kind === K.FunctionDeclaration || d?.initializer?.kind === K.ArrowFunction;
  }

  line(node) {
    return this.source.text.slice(0, node.getStart(this.source)).split("\n").length;
  }

  text(node) {
    return this.source.text.slice(node.getStart(this.source), node.end);
  }

  request(call, line) {
    const [method, path, ...rest] = call.arguments;
    // must внутри себя зовет call и передает свои method и path дальше: запросы это вызовы must, а не эта строка
    if (method && this.senderAround(call)) return [];
    const file = call.expression.text === "raw";
    const body = file ? rest[1] : rest[0];
    const sendsFile = file && !this.absent(rest[0]);
    const bodies = body ? this.bodies(body) : [{ shape: null, when: {} }];
    const out = [];
    for (const m of this.values(method)) {
      if (!METHODS.has(m.text)) throw new Unread(`метод «${m.text}»`);
      for (const p of this.values(path)) {
        const both = together(m.when, p.when);
        if (!both) continue;
        if (!/^\/[a-z]/.test(p.text)) throw new Unread(`адрес «${p.text}» не начинается с раздела API`);
        const [route, ...query] = p.text.split("?");
        const odd = route.split("/").find((s) => HOLE.test(s) && s.replace(HOLE, ""));
        if (odd) throw new Unread(`подстановка внутри части адреса «${odd.replace(HOLES, "{}")}»`);
        for (const b of bodies) {
          if (!together(both, b.when)) continue;
          out.push({ line, method: m.text, path: route.replace(HOLES, "{}"), query: this.query(query.join("?")), body: b.shape, ...(sendsFile ? { file: true } : {}) });
        }
      }
    }
    if (!out.length) throw new Unread("ни одного возможного запроса");
    return dedupe(out);
  }

  query(text) {
    if (!text) return [];
    return text.split("&").filter(Boolean).map((pair) => {
      const [name, value = ""] = pair.split("=");
      if (!/^[A-Za-z_][\w-]*~?$/.test(name)) throw new Unread(`параметр адреса «${pair}»`);
      return { name: name.replace(MAYBE, ""), sure: !name.endsWith(MAYBE), as: this.valueShape(value) };
    });
  }

  /** Вид одного значения адреса: сама подстановка, готовый текст или их смесь. */
  valueShape(text) {
    const whole = HOLE.exec(text);
    if (!whole) return [{ is: "string", only: [text] }];
    return whole[0] === text ? this.holes[whole[1]] : [{ is: "string" }];
  }

  /** Функция запроса (call, must, raw), внутри которой стоит этот вызов. */
  senderAround(node) {
    for (let n = node.parent; n; n = n.parent) {
      const name = n.kind === K.FunctionDeclaration || n.kind === K.VariableDeclaration ? n.name : null;
      if (name && this.isSender(name)) return true;
    }
    return false;
  }

  absent(node) {
    return !node || (node.kind === K.Identifier && node.text === "undefined");
  }

  /** Все значения, которые может принять строковое выражение. */
  values(node, env = new Map()) {
    switch (node.kind) {
      case K.StringLiteral:
      case K.NoSubstitutionTemplateLiteral:
      case K.NumericLiteral:
        return one(node.text);
      case K.ParenthesizedExpression:
      case K.AsExpression:
      case K.NonNullExpression:
        return this.values(node.expression, env);
      case K.TemplateExpression:
        return join([one(node.head.text), ...[...node.templateSpans].flatMap((s) => [this.values(s.expression, env), one(s.literal.text)])]);
      case K.ConditionalExpression:
        return this.branches(node, (n) => this.values(n, env));
      case K.BinaryExpression:
        if (node.operatorToken.kind === K.PlusToken) return join([this.values(node.left, env), this.values(node.right, env)]);
        break;
      case K.CallExpression:
        return this.result(node, env);
      case K.NewExpression:
        if (this.isParams(node)) return one(this.pairs(node, env).join("&"));
        break;
      case K.Identifier: {
        const d = this.declared(node);
        const given = env.get(d);
        // точное значение из места вызова, а если там просто строка, то тип самого параметра: он уже сужен условием
        if (given?.node) return this.attempt(() => this.values(given.node, given.env)) ?? this.byType(node);
        if (d?.kind === K.VariableDeclaration && d.initializer && this.isConst(d)) {
          if (this.isParams(d.initializer)) return this.searchParams(d, env);
          return this.values(d.initializer, env);
        }
        if (d?.kind === K.Parameter) {
          const sites = this.sites(d);
          if (sites) return sites.flatMap(({ node: s, when }) => this.values(s, env).flatMap((v) => this.at(v, when)));
        }
        break;
      }
    }
    return this.byType(node);
  }

  /** Вариант, верный только в одном месте вызова: метод, адрес и тело обертки берутся из одного и того же вызова. */
  at(variant, site) {
    const when = together(variant.when, site);
    return when ? [{ ...variant, when }] : [];
  }

  isParams(node) {
    return node.kind === K.NewExpression && this.text(node.expression) === "URLSearchParams";
  }

  /** Обе ветви условия, каждая со своим условием: тот же вопрос в методе, адресе и теле решается одинаково. */
  branches(node, read) {
    const test = this.text(node.condition);
    return [[node.whenTrue, true], [node.whenFalse, false]].flatMap(([branch, is]) =>
      read(branch).flatMap((x) => {
        const when = together(x.when, { [test]: is });
        return when ? [{ ...x, when }] : [];
      }));
  }

  /** Значение по типу: перечень строк раскрывается, остальное подстановка. */
  byType(node) {
    const type = this.checker.getTypeAtLocation(node);
    const parts = type.isUnionType() ? [...type.getTypes()] : [type];
    if (parts.every((t) => t.flags & T.StringLiteral)) return parts.flatMap((t) => one(t.value, { [this.text(node)]: t.value }));
    if (parts.every((t) => t.flags & (T.String | T.StringLiteral | T.Number | T.NumberLiteral | T.Boolean | T.BooleanLiteral))) return one(this.hole(this.shape(parts, 0)));
    throw new Unread(`выражение «${this.text(node).slice(0, 80)}»`);
  }

  result(node, env) {
    const callee = node.expression;
    if (callee.kind === K.PropertyAccessExpression) {
      if (callee.name.text === "toString" && !node.arguments.length) return this.values(callee.expression, env);
      return this.byType(node);
    }
    if (callee.kind !== K.Identifier) return this.byType(node);
    if (callee.text === "encodeURIComponent" || callee.text === "String") return this.values(node.arguments[0], env);
    if (QUERY_HELPERS.has(callee.text)) {
      const names = [...node.arguments].flatMap((a) => this.keys(a, env));
      return one(`?${names.join("&")}`);
    }
    const d = this.declared(callee);
    const fn = d?.kind === K.VariableDeclaration ? d.initializer : d;
    if (!fn?.body) return this.byType(node);
    const inner = new Map([...fn.parameters].map((p, i) => [p, { node: node.arguments[i], env }]));
    const answer = fn.body.kind === K.Block ? this.returned(fn.body) : fn.body;
    return this.values(answer, inner);
  }

  attempt(read) {
    try {
      return read();
    } catch (e) {
      if (e instanceof Unread) return null;
      throw e;
    }
  }

  returned(block) {
    const found = this.inside(block).filter((n) => n.kind === K.ReturnStatement);
    if (found.length !== 1 || !found[0].expression) throw new Unread("функция адреса с несколькими return");
    return found[0].expression;
  }

  inside(node) {
    return this.nodes.filter((n) => n !== node && n.pos >= node.pos && n.end <= node.end);
  }

  /** const q = new URLSearchParams(...); q.set("a", ...): имена параметров, а внутри условия они «не всегда». */
  searchParams(d, env) {
    const scope = this.scopeOf(d), pairs = [];
    pairs.push(...this.pairs(d.initializer, env));
    for (const n of this.inside(scope)) {
      if (n.kind !== K.Identifier || n.text !== d.name.text || n.pos < d.end || this.declared(n) !== d) continue;
      const verb = n.parent.kind === K.PropertyAccessExpression && n.parent.expression === n ? n.parent.name.text : null;
      if (verb === "toString" || verb === "size" || n.parent.kind === K.TemplateSpan || n.parent.kind === K.BinaryExpression) continue;
      const call = n.parent.parent;
      // второе имя или передача в функцию: что она допишет, отсюда не видно
      if (!verb) throw new Unread(`параметры адреса ${n.text} переданы дальше`);
      if (verb !== "set" && verb !== "append" || call.kind !== K.CallExpression || call.expression !== n.parent) throw new Unread(`параметры адреса меняет ${verb}`);
      const always = call.parent.kind === K.ExpressionStatement && call.parent.parent === scope;
      const [key, value] = call.arguments;
      // значение это параметр функции, который в этом вызове не передали: такой параметр адреса не уйдет
      if (value?.kind === K.Identifier && env.get(this.declared(value)) && !env.get(this.declared(value)).node) continue;
      const entries = this.entryKeys(key);
      if (entries) {
        pairs.push(...entries);
        continue;
      }
      const names = this.values(key, env).map((v) => v.text);
      if (names.some((k) => HOLE.test(k))) throw new Unread(`имя параметра адреса «${this.text(key)}»`);
      pairs.push(...names.map((k) => this.pair(`${k}${always && names.length === 1 ? "" : MAYBE}`, value, env)));
    }
    return one(pairs.join("&"));
  }

  /** Имя параметра и вид значения. Один вид на все варианты: перечень остается перечнем, остальное по типу. */
  pair(name, node, env) {
    const asText = node.kind === K.CallExpression && this.text(node.expression) === "String";
    const inner = asText ? node.arguments[0] : node;
    const type = this.checker.getTypeAtLocation(inner);
    // String(null) это слово null в адресе
    if (asText && (type.isUnionType() ? [...type.getTypes()] : [type]).some((t) => t.flags & (T.Null | T.Undefined))) return `${name}=${this.hole([{ is: "null" }, ...this.shape([type], 0).filter((v) => v.is !== "null")])}`;
    const known = (this.attempt(() => this.values(inner, env)) ?? []).map((v) => v.text);
    const shape = known.length && !known.some((t) => HOLE.test(t)) ? [{ is: "string", only: known }]
      : known.length === 1 ? this.valueShape(known[0]) : this.shape([type], 0);
    return `${name}=${this.hole(shape)}`;
  }

  pairs(node, env) {
    const [start] = node.arguments ?? [];
    return start ? this.keys(start, env) : [];
  }

  /** Поля объекта, из которого собраны параметры адреса, как имя=вид; необязательные с пометкой. */
  keys(node, env) {
    if (node.kind === K.ObjectLiteralExpression) {
      return [...node.properties].flatMap((p) => {
        if (p.kind === K.SpreadAssignment) return this.keys(p.expression, env);
        const type = this.checker.getTypeAtLocation(p.initializer ?? p.name), parts = type.isUnionType() ? [...type.getTypes()] : [type];
        return [this.pair(p.name.text + (parts.some((t) => t.flags & T.Undefined) ? MAYBE : ""), p.initializer ?? p.name, env)];
      });
    }
    if (node.kind === K.ParenthesizedExpression) return this.keys(node.expression, env);
    const given = node.kind === K.Identifier ? env.get(this.declared(node)) : null;
    if (given?.node) return this.keys(given.node, given.env);
    if (node.kind === K.ConditionalExpression) {
      const [yes, no] = [this.keys(node.whenTrue, env), this.keys(node.whenFalse, env)];
      const names = (list) => list.map((k) => k.split("=")[0]);
      return [...yes, ...no].map((k) => {
        const [name, value] = k.split("=");
        return `${name}${name.endsWith(MAYBE) || names(yes).includes(name) && names(no).includes(name) ? "" : MAYBE}=${value}`;
      });
    }
    return this.fieldNames(this.checker.getTypeAtLocation(node), node);
  }

  fieldNames(type, node) {
    if (!(type.flags & T.Object) || this.checker.getIndexInfoOfType(type, IndexKind.String)) throw new Unread(`параметры адреса «${this.text(node).slice(0, 60)}»`);
    const props = this.checker.getPropertiesOfType(type), types = props.length ? this.checker.getTypeOfSymbol(props) : [];
    return props.map((p, i) => `${p.name}${p.flags & SymbolFlags.Optional ? MAYBE : ""}=${this.hole(this.shape([types[i]], 0))}`);
  }

  /** for (const [key, value] of Object.entries(x ?? {})) if (value): имена и виды это поля типа x, пустые не отправляются. */
  entryKeys(key) {
    if (key.kind !== K.Identifier) return null;
    for (let n = key.parent; n; n = n.parent) {
      if (n.kind !== K.ForOfStatement || /^const \[(\w+)/.exec(this.text(n.initializer))?.[1] !== key.text) continue;
      if (!/^Object\.entries\(/.test(this.text(n.expression))) return null;
      let from = n.expression.arguments[0];
      if (from.kind === K.BinaryExpression) from = from.left;
      return this.fieldNames(this.checker.getNonNullableType(this.checker.getTypeAtLocation(from)), from).map((k) => {
        const [name, value] = k.split("=");
        return `${name.replace(MAYBE, "")}${MAYBE}=${this.hole(this.valueShape(value).filter((v) => v.is !== "null"))}`;
      });
    }
    return null;
  }

  scopeOf(node) {
    let n = node.parent;
    while (n.kind !== K.Block && n.kind !== K.SourceFile) n = n.parent;
    return n;
  }

  isConst(d) {
    return /^const\b/.test(this.text(d.parent));
  }

  /** Объявление имени в этом файле: ближайшее по вложенности. */
  declared(id) {
    const name = id.text;
    for (let scope = id.parent; scope; scope = scope.parent) {
      for (const p of scope.parameters ?? []) if (named(p.name, name)) return p;
      if (scope.kind !== K.Block && scope.kind !== K.SourceFile) continue;
      for (const s of scope.statements) {
        if (s.kind === K.FunctionDeclaration && s.name?.text === name) return s;
        if (s.kind !== K.VariableStatement) continue;
        for (const d of s.declarationList.declarations) if (named(d.name, name)) return d.name.kind === K.Identifier ? d : d.name;
      }
    }
    return null;
  }

  /** Что передают в параметр функции этого файла (base у pageEditApi); у методов самого API вызовов здесь нет. */
  sites(param) {
    const fn = param.parent, holder = fn.kind === K.FunctionDeclaration ? fn : fn.parent;
    if (holder.kind !== K.VariableDeclaration && holder.kind !== K.FunctionDeclaration) return null;
    const at = [...fn.parameters].indexOf(param);
    const name = holder.name.text;
    const given = this.calls.filter((c) => c.expression.kind === K.Identifier && c.expression.text === name && this.declared(c.expression) === holder)
      .map((c, i) => ({ node: c.arguments[at], when: { [`вызов ${name}`]: i } }));
    return given.length ? given : null;
  }

  /** Возможные тела запроса: форма типа либо null, когда тела нет. */
  bodies(node) {
    if (this.absent(node)) return [{ shape: null, when: {} }];
    if (node.kind === K.ParenthesizedExpression) return this.bodies(node.expression);
    if (node.kind === K.ConditionalExpression) return this.branches(node, (n) => this.bodies(n));
    const d = node.kind === K.Identifier ? this.declared(node) : null;
    if (d?.kind === K.VariableDeclaration && d.initializer && this.isConst(d) && !d.type) return this.bodies(d.initializer);
    const sites = d?.kind === K.Parameter ? this.sites(d) : null;
    if (sites) return sites.flatMap(({ node: s, when }) => this.bodies(s).flatMap((b) => this.at(b, when)));
    if (node.kind === K.ObjectLiteralExpression) return [{ shape: [this.literal(node)], when: {} }];
    const type = this.checker.getTypeAtLocation(node);
    const parts = type.isUnionType() ? [...type.getTypes()] : [type];
    const real = parts.filter((t) => !(t.flags & (T.Undefined | T.Void)));
    return [
      ...(real.length < parts.length ? [{ shape: null, when: {} }] : []),
      ...(real.length ? [{ shape: this.shape(real, 0), when: {} }] : []),
    ];
  }

  /** Объект, записанный прямо в запросе. Поля с готовым значением берем из кода: у самого типа "a" уже расширено до string. */
  literal(node) {
    const shape = this.object(this.checker.getTypeAtLocation(node), 0);
    [...node.properties].forEach((p, i, all) => {
      if (p.kind !== K.PropertyAssignment || all.slice(i + 1).some((x) => x.kind === K.SpreadAssignment)) return;
      if (p.initializer.kind === K.StringLiteral) shape.fields[p.name.text].as = [{ is: "string", only: [p.initializer.text] }];
    });
    return shape;
  }

  /** Тип как список вариантов JSON: {is: "string", only: [...]}, {is: "object", fields}, {is: "array", of}, {is: "any"}. */
  shape(types, depth) {
    const out = [], only = { string: [], number: [], boolean: [] }, open = new Set();
    for (const t of types.flatMap((x) => (x.isUnionType() ? [...x.getTypes()] : [x]))) {
      const f = t.flags;
      if (f & (T.Undefined | T.Void)) continue;
      if (f & (T.Any | T.Unknown | T.TypeParameter) || depth > DEEP) return [{ is: "any" }];
      if (f & T.Null) out.push({ is: "null" });
      else if (f & T.StringLiteral) only.string.push(t.value);
      else if (f & T.NumberLiteral) only.number.push(t.value);
      else if (f & T.BooleanLiteral) only.boolean.push(t.value);
      else if (f & (T.String | T.TemplateLiteral)) open.add("string");
      else if (f & T.Number) open.add("number");
      else if (f & T.Boolean) open.add("boolean");
      else if (this.checker.isArrayType(t) || this.checker.isTupleType(t)) out.push({ is: "array", of: this.shape(this.checker.getTypeArguments(t), depth + 1) });
      else if (f & (T.Object | T.Intersection)) out.push(this.object(t, depth));
      else throw new Unread(`тип тела «${this.checker.typeToString(t).slice(0, 80)}»`);
    }
    for (const is of Object.keys(only)) if (open.has(is)) out.push({ is }); else if (only[is].length) out.push({ is, only: only[is] });
    return out;
  }

  object(type, depth) {
    const props = this.checker.getPropertiesOfType(type), index = this.checker.getIndexInfoOfType(type, IndexKind.String);
    const types = props.length ? this.checker.getTypeOfSymbol(props) : [];
    const fields = {};
    props.forEach((p, i) => {
      const parts = types[i].isUnionType() ? [...types[i].getTypes()] : [types[i]];
      const optional = Boolean(p.flags & SymbolFlags.Optional) || parts.some((t) => t.flags & T.Undefined);
      fields[p.name] = { sure: !optional, as: this.shape(parts, depth + 1) };
    });
    return { is: "object", fields, ...(index ? { rest: this.shape([index.valueType], depth + 1) } : {}) };
  }
}

/** Имя объявлено прямо или внутри { a, b: [c] }. */
function named(pattern, name) {
  if (pattern.kind === K.Identifier) return pattern.text === name;
  return [...pattern.elements].some((e) => e.name && named(e.name, name));
}

function dedupe(rows) {
  return [...new Map(rows.map((r) => [JSON.stringify(r), r])).values()];
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const [file = resolve(WEB, "src/api/client.ts"), config = resolve(WEB, "tsconfig.json")] = process.argv.slice(2);
  process.stdout.write(`${JSON.stringify(readCalls(file, config))}\n`);
}
