import { describe, expect, it } from "vitest";
import type { CompanyItem, CompanyProfileState } from "./api/types";
import { demoCompanyProfile } from "./api/mockCompanyProfile";
import { nextChoice } from "./screens/CompanyProfile";
import { analysisLine, ANSWERED, applyOp, applyOps, conflictQuestion, confirmLeftText, extraHasItems, fieldLabel, layout, markOf, refreshWaitText, seenFields, sensitiveLines } from "./companyForm";

const item = (over: Partial<CompanyItem> = {}): CompanyItem => ({ id: "x", text: "т", status: "found", origin: "site", sensitive: false, sources: [{ page_title: "П" }], conflict: null, ...over });
const ready = (): CompanyProfileState => demoCompanyProfile("ready");

describe("«О компании»: раскладка по блокам (решение 935, раздел 6.1)", () => {
  it("Главное: company, services, regions первыми; чувствительное отдельно; свернутое в «Дополнительно»", () => {
    const l = layout(ready().fields);
    expect(l.main.map((f) => f.id).slice(0, 3)).toEqual(["company", "services", "regions"]);
    expect(l.sensitive.map((g) => g.field.id)).toEqual(["price_note", "experience", "facts"]);
    expect(l.extra.map((f) => f.id)).toEqual(["topic", "sources", "tone", "competitors"]);
    // чувствительное не попадает ни в «Главное», ни в свернутое
    expect([...l.main, ...l.extra].flatMap((f) => f.items).some((i) => i.sensitive)).toBe(false);
  });

  it("сверху пять главных полей по порядку; слова, которых избегать, свернуты, и свое в них подтверждается без раскрытия", () => {
    const s = ready();
    const own = item({ id: "b1", origin: "client", sources: [] });
    s.fields.push(
      { id: "goal", required: false, collapsed: false, empty_text: null, items: [] },
      { id: "banned_words", required: false, collapsed: false, empty_text: null, items: [own] },
      { id: "audience", required: false, collapsed: false, empty_text: null, items: [] },
    );
    expect(layout(s.fields).main.map((f) => f.id)).toEqual(["company", "services", "regions", "audience", "goal"]);
    expect(layout(s.fields).extra.map((f) => f.id)).toContain("banned_words");
    expect(seenFields(s, false)).toContain("banned_words");
    expect(seenFields(s, false)).not.toContain("topic");
    // найденное на сайте без раскрытия не подтверждается
    s.fields.find((f) => f.id === "banned_words")!.items.push(item({ id: "b2" }));
    expect(seenFields(s, false)).not.toContain("banned_words");
    expect(seenFields(s, true)).toContain("banned_words");
    // противоречие прятать нельзя
    s.fields.find((f) => f.id === "banned_words")!.items.push(item({ id: "b3", status: "needs_input" }));
    expect(layout(s.fields).main.map((f) => f.id)).toContain("banned_words");
  });

  it("пустые цены и опыт показываются в блоке «Цены, цифры и обещания» с «Не нашли на сайте», не в «Главном»", () => {
    const l = layout(demoCompanyProfile("unavailable").fields.concat([{ id: "price_note", required: false, collapsed: false, empty_text: null, items: [] }]));
    expect(l.sensitive.map((g) => g.field.id)).toEqual(["price_note"]);
    expect(l.main.map((f) => f.id)).toEqual(["company", "services", "regions"]);
  });

  it("чувствительное значение в свернутом поле все равно в развернутом блоке, а поле считается показанным", () => {
    const s = ready();
    s.fields.push({ id: "banned_words", required: false, collapsed: true, empty_text: null, items: [item({ id: "s1", sensitive: true })] });
    expect(layout(s.fields).sensitive.some((g) => g.field.id === "banned_words")).toBe(true);
    expect(seenFields(s, false)).toContain("banned_words");
  });

  it("свернутое поле с обычными и чувствительными значениями без раскрытия не показано целиком: в seen его нет", () => {
    const s = ready();
    s.fields.push({ id: "banned_words", required: false, collapsed: true, empty_text: null, items: [item({ id: "s1", sensitive: true }), item({ id: "p1" })] });
    expect(seenFields(s, false)).not.toContain("banned_words");
    expect(seenFields(s, true)).toContain("banned_words");
    expect(extraHasItems(s)).toBe(true);
  });
});

describe("пометки текстом", () => {
  it("найдено, предложено с причиной, подтверждено, нужно уточнить, свое", () => {
    expect(markOf(item()).text).toBe("Найдено на сайте");
    expect(markOf(item({ status: "suggested", origin: "system", reason: "по словам «для бизнеса» на 3 страницах" }))).toMatchObject({ text: "Предложено системой", reason: "по словам «для бизнеса» на 3 страницах" });
    expect(markOf(item({ status: "confirmed" })).text).toBe("Подтверждено");
    expect(markOf(item({ status: "needs_input", conflict: [{ text: "a", page_title: null, quote: "a" }] }))).toMatchObject({ text: "Нужно уточнить", reason: "на сайте разные значения" });
    expect(markOf(item({ origin: "client", sources: [] })).text).toBe("Добавлено вами");
    expect(markOf(item({ origin: "client", status: "suggested" })).text).toBe("Изменено вами");
  });

  it("незнакомое поле подписано словом, а не кодом", () => {
    expect(fieldLabel("company")).toBe("Чем занимается компания");
    expect(fieldLabel("zzz")).toBe("Другое");
  });
});

describe("операции черновика на экране (раздел 8.3)", () => {
  it("ответили на вопрос о цели: у пустого поля цели не стоит «Не нашли на сайте»; ответ сняли: слов об ответе нет", () => {
    const s = ready();
    s.fields = [{ id: "goal", required: false, collapsed: false, empty_text: "Не нашли на сайте", items: [] }];
    s.questions = [{ id: "q_goal", text: "?", multiple: true, options: [{ id: "leads", label: "Больше заявок", preselected: false }] }];
    const chosen = applyOp(s, { op: "choose", field: "q_goal", value: "leads" });
    expect(chosen.fields[0].empty_text).toBe(ANSWERED);
    expect(applyOp(chosen, { op: "choose", field: "q_goal", value: "" }).fields[0].empty_text).toBeNull();
    expect(applyOp(s, { op: "set_text", field: "q_goal", value: "Звонки" }).fields[0].empty_text).toBe(ANSWERED);
    expect(applyOp(s, { op: "set_text", field: "q_goal", value: " " }).fields[0].empty_text).toBe("Не нашли на сайте");
  });

  it("регионы: «Вся Россия» закрывает обязательное поле, свой ответ нет; убранный регион ответом не считается", () => {
    const s = ready();
    const regions = (items: CompanyItem[]) => ({ id: "regions", required: true, collapsed: false, empty_text: items.length ? null : "Не нашли на сайте", items });
    const q = (own = "", pre = false) => ({ id: "q_regions", text: "?", multiple: true, own, options: [{ id: "x", label: "Омск", preselected: pre }, { id: "russia", label: "Вся Россия", preselected: false }] });
    const none = { ...s, fields: [regions([])], questions: [q()], required_missing: ["regions"] };
    const all = applyOp(none, { op: "choose", field: "q_regions", value: "russia" });
    expect([all.required_missing, all.fields[0].empty_text]).toEqual([[], ANSWERED]);
    expect(applyOp(all, { op: "choose", field: "q_regions", value: "" }).required_missing).toEqual(["regions"]);
    const own = applyOp(none, { op: "set_text", field: "q_regions", value: "Урал" });
    expect([own.required_missing, own.fields[0].empty_text]).toEqual([["regions"], "Не нашли на сайте"]);
    expect(applyOp(none, { op: "add", field: "regions", item_id: "n", value: "Томск" }).required_missing).toEqual([]);
    const gone = applyOp({ ...s, fields: [regions([item({ id: "x", priority: true })])], questions: [q("", true)] }, { op: "remove", field: "regions", item_id: "x" });
    expect(gone.fields[0].empty_text).toBeNull();
  });
  it("add с тем же id второй раз ничего не добавляет: повтор после 409 безопасен", () => {
    const op = { op: "add" as const, field: "services", item_id: "n1", value: "Шумоглушение" };
    const once = applyOp(ready(), op);
    const twice = applyOp(once, op);
    expect(twice.fields.find((f) => f.id === "services")!.items.filter((i) => i.id === "n1")).toHaveLength(1);
    expect(once.fields.find((f) => f.id === "services")!.items.at(-1)).toMatchObject({ origin: "client", text: "Шумоглушение" });
  });

  it("move, remove, mark_priority, set_text", () => {
    let s = applyOp(ready(), { op: "move", field: "services", item_id: "i4", value: "0" });
    expect(s.fields.find((f) => f.id === "services")!.items.map((i) => i.id)).toEqual(["i4", "i2", "i3"]);
    s = applyOp(s, { op: "remove", field: "services", item_id: "i3" });
    expect(s.fields.find((f) => f.id === "services")!.items.map((i) => i.id)).toEqual(["i4", "i2"]);
    s = applyOp(s, { op: "mark_priority", field: "services", item_id: "i4", value: "1" });
    expect(s.fields.find((f) => f.id === "services")!.items[0].priority).toBe(true);
    s = applyOp(s, { op: "set_text", field: "company", item_id: "i1", value: "Вентиляция" });
    expect(s.fields.find((f) => f.id === "company")!.items[0]).toMatchObject({ text: "Вентиляция", origin: "client" });
  });

  it("choose несет весь выбор (решение 967): отмечены ровно перечисленные; вопрос 1 ставит «в первую очередь» и порядок", () => {
    const picked = (s: CompanyProfileState, id: string) => s.questions.find((q) => q.id === id)!.options.filter((o) => o.preselected).map((o) => o.id);
    let s = applyOp(ready(), { op: "choose", field: "q_avoid", value: "no_prices,no_terms" });
    expect(picked(s, "q_avoid")).toEqual(["no_prices", "no_terms"]);
    s = applyOp(s, { op: "choose", field: "q_avoid", value: "no_terms" });
    expect(picked(s, "q_avoid")).toEqual(["no_terms"]);
    s = applyOp(s, { op: "choose", field: "q_services", value: "i3,i2" });
    const svc = s.fields.find((f) => f.id === "services")!.items;
    expect(svc.slice(0, 2).map((i) => [i.id, i.priority])).toEqual([["i3", true], ["i2", true]]);
    expect(svc.slice(2).every((i) => !i.priority)).toBe(true);
    expect(svc.length).toBe(ready().fields.find((f) => f.id === "services")!.items.length); // невыбранное остается
    expect(applyOp(s, { op: "choose", field: "q_avoid", value: "" }).questions.find((q) => q.id === "q_avoid")!.options.every((o) => !o.preselected)).toBe(true);
  });

  it("свой ответ: set_text по id вопроса без item_id, пустой убирает; повтор не дублирует", () => {
    const op = { op: "set_text" as const, field: "q_audience", value: "Управляющие компании" };
    const s = applyOps(ready(), [op, op]);
    expect(s.questions.find((q) => q.id === "q_audience")!.own).toBe("Управляющие компании");
    expect(applyOp(s, { op: "set_text", field: "q_audience", value: "" }).questions.find((q) => q.id === "q_audience")!.own).toBe("");
  });

  it("nextChoice: снятие, одиночный выбор, не больше трех услуг в первую очередь", () => {
    const q = (id: string, multiple: boolean, on: string[]) => ({ id, text: "", multiple, own: "", options: ["a", "b", "c", "d"].map((x) => ({ id: x, label: x, preselected: on.includes(x) })) });
    expect(nextChoice(q("q_avoid", true, ["a", "b"]), "a")).toEqual(["b"]);
    expect(nextChoice(q("q_avoid", true, ["a"]), "c")).toEqual(["a", "c"]);
    expect(nextChoice(q("q_goal", false, ["a"]), "c")).toEqual(["c"]);
    expect(nextChoice(q("q_services", true, ["a", "b", "c"]), "d")).toBeNull();
    expect(nextChoice(q("q_services", true, ["a", "b", "c"]), "a")).toEqual(["b", "c"]);
  });

  it("resolve противоречия: первая цена, обе, не писать", () => {
    const s = demoCompanyProfile("price_conflict");
    const price = (x: CompanyProfileState) => x.fields.find((f) => f.id === "price_note")!.items;
    expect(price(applyOp(s, { op: "resolve", field: "price_note", item_id: "i7", value: "0" }))[0]).toMatchObject({ text: "7 500 руб за точку", status: "found", conflict: null });
    expect(price(applyOp(s, { op: "resolve", field: "price_note", item_id: "i7", value: "both" }))[0].text).toBe("7 500 руб за точку; 8 000 руб за точку");
    expect(price(applyOp(s, { op: "resolve", field: "price_note", item_id: "i7", value: "none" }))).toEqual([]);
  });

  it("любая правка клиента делает «есть что подтверждать», rebase нет", () => {
    const s = { ...demoCompanyProfile("changes") };
    expect(s.needs_confirm).toBe(false);
    expect(applyOps(s, [{ op: "rebase", field: "company", keep: "draft" }]).needs_confirm).toBe(false);
    expect(applyOps(s, [{ op: "remove", field: "services", item_id: "i3" }]).needs_confirm).toBe(true);
  });

  it("незнакомое поле или элемент: без изменений", () => {
    const s = ready();
    expect(applyOp(s, { op: "remove", field: "nope", item_id: "i1" })).toBe(s);
    expect(applyOp(s, { op: "remove", field: "services", item_id: "nope" })).toBe(s);
  });
});

describe("подтверждение: что показано клиенту (seen)", () => {
  it("свернутое «Дополнительно» входит только после раскрытия, вопросы входят всегда", () => {
    const s = ready();
    const closed = seenFields(s, false);
    expect(closed).toContain("company");
    expect(closed).toContain("q_goal");
    expect(closed).not.toContain("topic");
    expect(seenFields(s, true)).toContain("topic");
    expect(extraHasItems(s)).toBe(true);
  });

  it("итог: «Нужно уточнить» и «Не просмотрено: Дополнительно»", () => {
    expect(confirmLeftText(["price_note"], ["topic"], new Set(["topic"]))).toBe("Нужно уточнить: Цены и как о них говорить. Не просмотрено: Дополнительно");
    expect(confirmLeftText([], [], new Set())).toBeNull();
  });
});

describe("строка состояния изучения сайта", () => {
  it("тексты раздела 6.1 с правильными окончаниями", () => {
    expect(analysisLine({ status: "running", pages_read: 12, facts: 3, finished_at: null, reason_text: null })).toMatchObject({
      text: "Изучаем ваш сайт: прочитали 12 страниц. Можно отвечать на вопросы, остальное появится само",
      running: true,
    });
    expect(analysisLine({ status: "done", pages_read: 9, facts: 23, finished_at: "t", reason_text: null }).text).toBe("Готово: нашли 23 сведения на 9 страницах");
    expect(analysisLine({ status: "done", pages_read: 1, facts: 21, finished_at: "t", reason_text: null }).text).toBe("Готово: нашли 21 сведение на 1 странице");
    expect(analysisLine({ status: "unavailable", pages_read: 0, facts: 0, finished_at: "t", reason_text: "сайт не отвечает" })).toMatchObject({
      text: "Сайт не открылся: сайт не отвечает. Ответьте на вопросы: заполнить анкету можно и без сайта",
      tone: "warn",
    });
    expect(analysisLine({ status: "partial", pages_read: 1, facts: 1, finished_at: "t", reason_text: null }).text).toMatch(/^Сайт показывает текст только после загрузки в браузере/);
  });

  it("лимит повторной проверки словами", () => {
    const now = Date.parse("2026-12-18T12:00:00Z");
    expect(refreshWaitText(360, "2026-12-18T11:56:00Z", now)).toBe("Сайт проверяли 4 минуты назад, следующая проверка через 6 минут");
    expect(refreshWaitText(600, "2026-12-18T12:00:00Z", now)).toBe("Сайт проверяли только что, следующая проверка через 10 минут");
    // без времени прошлого запуска «проверяли ... назад» не выдумываем: 429 мог дать другой предел
    expect(refreshWaitText(360)).toBe("Следующая проверка через 6 минут");
    expect(refreshWaitText(360, "мусор", now)).toBe("Следующая проверка через 6 минут");
  });

  it("противоречие: вопрос с обеими ценами и страницами, варианты нажатием", () => {
    const it = demoCompanyProfile("price_conflict").fields.find((f) => f.id === "price_note")!.items[0];
    const q = conflictQuestion("price_note", it);
    expect(q.text).toBe("На сайте разные цены. Какую использовать?");
    expect(q.options.map((o) => o.label)).toEqual(["Вариант 1", "Вариант 2", "Обе с пояснением", "Не писать цену"]);
  });
});



it("показывает длинное ценовое сведение строками без потери сумм и номера закона", () => {
  const text = "По 44-ФЗ стоимость от 7 500 руб.; " + "Условия для организаций уточняются отдельно. ".repeat(5) + "Цена от 8 000 руб.";
  const lines = sensitiveLines(text);
  expect(lines.length).toBeGreaterThan(1);
  expect(lines.join(" ")).toBe(text);
  expect(lines[0]).toContain("44-ФЗ");
});
