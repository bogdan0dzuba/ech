import { beforeEach, describe, expect, it } from "vitest";
import { normalizeCompanyChanges, normalizeCompanyConfirm, normalizeCompanyProfile, normalizeCompanySource } from "./companyProfile";
import { createMockApi } from "./mock";
import { COMPANY_DEMO_KINDS, DEMO_RESEARCH_MS, demoCompanyChanges, demoCompanyProfile, demoGet, setCompanyDemoKind } from "./mockCompanyProfile";
import { ApiRequestError } from "./types";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}

describe("«О компании»: разбор ответа сервера (раздел 8.3 плана, решение 935)", () => {
  it("пустое состояние заглушки П0 разбирается как «еще не запускали»", () => {
    const st = normalizeCompanyProfile({
      enabled: true, analysis: { status: "not_started", pages_read: 0, facts: 0, finished_at: null, reason_text: null },
      fields: [], questions: [], changes_pending: 0, version: 0, saved_at: null, confirmed_at: null, needs_confirm: false, unseen: [], required_missing: [],
    });
    expect(st).toMatchObject({ enabled: true, version: 0, fields: [], saved_at: null, needs_confirm: false });
    expect(st.analysis.status).toBe("not_started");
  });

  it("непонятный статус элемента не подтверждается молча, непонятное изучение это «не запускали»", () => {
    const st = normalizeCompanyProfile({
      enabled: true, analysis: { status: "weird" },
      fields: [{ id: "services", required: true, collapsed: false, items: [{ id: "a", text: "Монтаж", status: "confirmed2", origin: "alien", sensitive: false }] }],
    });
    expect(st.analysis.status).toBe("not_started");
    expect(st.fields[0].items[0]).toMatchObject({ status: "needs_input", origin: "site", conflict: null, sources: [] });
  });

  it("нет данных остается null и пустым списком, не нулем и не выдумкой", () => {
    const st = normalizeCompanyProfile({ enabled: false });
    expect(st).toMatchObject({ enabled: false, saved_at: null, confirmed_at: null, fields: [], unseen: [], changes_pending: 0 });
    expect(() => normalizeCompanyProfile(null)).toThrow(ApiRequestError);
    expect(() => normalizeCompanyProfile([])).toThrow(ApiRequestError);
  });

  it("предложения, источник и итог подтверждения", () => {
    expect(normalizeCompanyChanges({ changes: [{ id: "c", field: "services", action: "remove", item_id: "i", old_text: "А", new_text: null, sources: [{ page_title: "Цены", quote: "ц" }] }, { id: "d", action: "zzz" }] }))
      .toMatchObject([{ id: "c", action: "remove", item_id: "i", new_text: null }, { id: "d", action: "add" }]);
    expect(normalizeCompanyChanges({})).toEqual([]);
    expect(normalizeCompanySource({ page_url: "https://x.example/p", page_title: "П", quotes: ["ц", 3], captured_at: "2026-12-18T00:00:00Z" })).toMatchObject({ quotes: ["ц"] });
    expect(() => normalizeCompanySource({ page_url: "javascript:alert(1)", quotes: [] })).toThrow(ApiRequestError); // адрес источника только http и https
    expect(normalizeCompanyConfirm({ confirmed_at: "t", fields: ["a"], left: ["b"], unseen: [] })).toEqual({ confirmed_at: "t", fields: ["a"], left: ["b"], unseen: [], new_items: [] });
    // решение 967: new_items объектами {field, id} и новая версия черновика
    expect(normalizeCompanyConfirm({ confirmed_at: "t", fields: [], left: [], unseen: [], new_items: [{ field: "services", id: "x1" }, "x2", { id: 5 }], version: 7 })).toMatchObject({ new_items: ["x1", "x2"], version: 7 });
  });
});

describe("демо «О компании» повторяет контракт сервера", () => {
  beforeEach(() => setCompanyDemoKind("ready"));

  it("каждое демо-состояние проходит тот же разбор, что ответ сервера, без потерь", () => {
    for (const kind of COMPANY_DEMO_KINDS) {
      const demo = demoCompanyProfile(kind);
      expect(normalizeCompanyProfile(JSON.parse(JSON.stringify(demo))), kind).toEqual(demo);
    }
  });

  it("состояния раздела 10.2 плана: идет изучение, готово, сайт недоступен, сайт в браузере, предложения, конфликт цен", () => {
    expect(demoCompanyProfile("researching").analysis.status).toBe("running");
    expect(demoCompanyProfile("ready").analysis.status).toBe("done");
    expect(demoCompanyProfile("unavailable").analysis).toMatchObject({ status: "unavailable", facts: 0 });
    expect(demoCompanyProfile("browser_site").analysis.status).toBe("partial");
    expect(demoCompanyProfile("changes").changes_pending).toBe(demoCompanyChanges("changes").length);
    const conflict = demoCompanyProfile("price_conflict").fields.flatMap((f) => f.items).find((i) => i.status === "needs_input");
    expect(conflict?.sensitive).toBe(true);
    expect(conflict?.conflict?.length).toBe(2);
    expect(demoCompanyChanges("ready")).toEqual([]);
  });

  it("чувствительное (цены, опыт в годах) не лежит в свернутом «Дополнительно» и не бывает «предложено системой»", () => {
    for (const kind of COMPANY_DEMO_KINDS) {
      for (const f of demoCompanyProfile(kind).fields) {
        for (const i of f.items) {
          if (!i.sensitive) continue;
          expect(f.collapsed, `${kind}/${f.id}`).toBe(false);
          expect(i.status, `${kind}/${i.id}`).not.toBe("suggested");
        }
      }
    }
  });

  it("в демо-текстах нет буквы «ё»", () => {
    const text = JSON.stringify(COMPANY_DEMO_KINDS.map((k) => [demoCompanyProfile(k), demoCompanyChanges(k)]));
    expect(/[ёЁ]/.test(text)).toBe(false);
  });

  it("мок-API отвечает по выбранному состоянию, источник известного элемента есть, неизвестного нет", async () => {
    const api = createMockApi(memoryStorage(), "?mock=connected&mock_login=1&mock_company=changes");
    await api.me();
    const st = await api.getCompanyProfile();
    expect(st.changes_pending).toBe(2);
    expect((await api.getCompanyChanges()).map((c) => c.id)).toEqual(["c1", "c2"]);
    expect((await api.getCompanySource("i1")).page_url).toMatch(/^https:\/\//);
    await expect(api.getCompanySource("nope")).rejects.toMatchObject({ code: "item_not_found", status: 404 });
    expect(await api.patchCompanyDraft(3, [])).toMatchObject({ version: 4 });
    // версия проверяется, как на сервере: устаревшая дает 409 version_conflict
    await expect(api.patchCompanyDraft(3, [])).rejects.toMatchObject({ code: "version_conflict", status: 409 });
    expect((await api.decideCompanyChanges(4, ["c1"], true)).version).toBe(5);
    expect((await api.getCompanyChanges()).map((c) => c.id)).toEqual(["c2"]);
    expect((await api.getCompanyProfile()).changes_pending).toBe(1);
  });

  it("по умолчанию выключено: 404 feature_off, кабинет показывает прежнюю анкету", async () => {
    const api = createMockApi(memoryStorage(), "?mock=connected&mock_login=1&mock_company=off");
    await api.me();
    await expect(api.getCompanyProfile()).rejects.toMatchObject({ code: "feature_off", status: 404 });
  });

  it("изучение сайта заканчивается само, подтверждение помечает значения", async () => {
    const api = createMockApi(memoryStorage(), "?mock=connected&mock_login=1&mock_company=researching");
    await api.me();
    expect((await api.getCompanyProfile()).analysis.status).toBe("running");
    expect(demoGet(Date.now() + 1000)).toMatchObject({ analysis: { status: "running" } });
    expect(demoGet(Date.now() + DEMO_RESEARCH_MS + 1000)).toMatchObject({ analysis: { status: "done" } });
    const done = await api.getCompanyProfile();
    expect(done.analysis.status).toBe("done");
    await api.confirmCompanyProfile({ version: done.version, seen_version: done.version, ops: [], seen: ["company"] });
    const after = await api.getCompanyProfile();
    expect(after.needs_confirm).toBe(false);
    expect(after.fields.find((f) => f.id === "company")?.items[0].status).toBe("confirmed");
  });

  it("подтверждение оставляет «нужно уточнить» в left и не подтверждает их", async () => {
    const api = createMockApi(memoryStorage(), "?mock=connected&mock_login=1&mock_company=price_conflict");
    await api.me();
    const res = await api.confirmCompanyProfile({ version: 3, seen_version: 3, ops: [], seen: ["company", "price_note"] });
    expect(res.left).toEqual(["price_note"]);
    expect(res.fields).toEqual(["company"]);
  });
});
