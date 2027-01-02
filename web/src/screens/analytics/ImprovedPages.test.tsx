import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { normalizePageImprove } from "../../api/client";
import { ApiProvider } from "../../api/context";
import { createMockApi } from "../../api/mock";
import { demoPageImprove } from "../../api/mockPageEdit";
import type { ImprovedPage, PageImprove } from "../../api/types";
import { ImprovedPages, improveText } from "./ImprovedPages";

const NONE = { total: 0, better: 0, returned: 0, waiting: 0 };
const page = (over: Partial<ImprovedPage>): ImprovedPage => ({ ...demoPageImprove().items[1], reason: null, ...over });
function show(data: PageImprove | Error) {
  const api = { ...createMockApi(), getPageImprove: vi.fn(async () => { if (data instanceof Error) throw data; return data; }) };
  return render(<MemoryRouter><ApiProvider api={api}><ImprovedPages /></ApiProvider></MemoryRouter>);
}
const box = async () => (await screen.findByText(/Слабые страницы|новых заголовков|приостановлено: сами|улучшили сами/)).closest('[data-role="improved"]')!;

describe("Улучшили сами", () => {
  it("каждая страница в одном числе, было и стало, числа до и после", async () => {
    show(demoPageImprove());
    const text = (await box()).textContent!;
    expect(text).toContain("3 страницы, нажимают чаще: 1, вернули прежний: 1, ждем чисел: 1.");
    expect(text).toContain("Было: Кухни. Стало: Как выбрать кухню: таблица размеров");
    expect(text).toContain("до правки 1200 показов и 7 кликов, после 1340 показов и 41 клик");
    expect(text).toContain("Стало хуже, вернули прежние заголовок и описание.");
    expect(text).toContain("посчитаем после 27.01.2027");
  });

  it.each([
    [{ enabled: true, running: true, numbers: false, preparing: 0, personal: 0, counts: NONE, items: [] }, /Проверка страниц выключена/],
    [{ enabled: true, running: true, numbers: true, preparing: 2, personal: 0, counts: NONE, items: [] }, /Собираем тексты для новых заголовков/],
    [{ enabled: true, running: true, numbers: true, preparing: 0, personal: 0, counts: NONE, items: [] }, /Пока ни одной не меняли/],
    [{ enabled: true, running: false, numbers: true, preparing: 2, personal: 0, counts: NONE, items: [] }, /сейчас приостановлено: сами ничего не меняем/],
  ])("пока ничего не меняли: говорим почему", async (data, said) => {
    show(data);
    expect((await box()).textContent).toMatch(said);
  });

  it("без разрешения блока нет", async () => {
    const { container } = show({ enabled: false, running: true, numbers: true, preparing: 0, personal: 0, counts: NONE, items: [] });
    await vi.waitFor(() => expect(container.textContent).toBe(""));
  });

  it("улучшение остановили у всех: сравнение не обещаем", async () => {
    show({ ...demoPageImprove(), running: false });
    const text = (await box()).textContent!;
    expect(text).toContain("Сравнение чисел сейчас приостановлено.");
    expect(text).toContain("сравнение приостановлено: 1.");
    expect(text).not.toMatch(/посчитаем|ждем чисел/);
    for (const wordpress of [true, false]) {
      expect(improveText(page({ status: "returning", result: "worse", wordpress }), false)).toContain("пока не вернули");
      const sent = improveText(page({ status: "applying", result: null, wordpress }), false);
      expect(sent).toContain("пока не проверяем");
      expect(sent).not.toContain("ждем");
    }
  });

  it("прежний ответ сервера без этого поля: улучшение идет", () => {
    expect(normalizePageImprove({ enabled: true, items: [] }).running).toBe(true);
    expect(normalizePageImprove({ enabled: true, running: false, items: [] }).running).toBe(false);
  });

  it("сбой загрузки виден", async () => {
    show(new Error("нет"));
    expect(await screen.findByText(/не загрузилось/)).toBeTruthy();
  });

  it.each([
    [{ status: "applying", result: null }, "Правку отправили в репозиторий"],
    [{ status: "watching", result: null, due_at: null }, "не сравниваем"],
    [{ result: "unknown", reason: "no_permission" }, "Сравнивать не стали"],
    [{ status: "returning", result: "worse" }, "возвращаем прежние"],
    [{ status: "stopped", result: null, reason: "closed" }, "закрыли в репозитории"],
    [{ status: "stopped", result: null, reason: "новый код" }, "Правка не дошла до сайта."],
    [{ result: "worse", reason: "not_returned" }, "вернуть прежнее само не вышло"],
    [{ result: null, reason: "not_returned" }, "вернуть не вышло"],
    [{ status: "stopped", result: null, reason: "edited" }, "поменяли и после нас"],
    [{ result: null, reason: "rolled_back", returned: true }, "Вернули прежние"],
    [{ result: null, reason: "replaced" }, "меняли еще раз"],
    [{ result: "better" }, "чем на такие же страницы без правки"],
    [{ result: "better", reason: "no_control" }, "наблюдение, а не доказанный вклад"],
    [{ result: "same", reason: "position" }, "место в выдаче стало выше"],
    [{ result: "same" }, "Заметной разницы нет."],
    [{ result: "unknown", reason: "late" }, "позже, чем мы ждали"],
    [{ result: "unknown", reason: "few_shows" }, "судить не по чему"],
  ] as [Partial<ImprovedPage>, string][])("итог словами: %j", (over, said) => {
    expect(improveText(page(over))).toContain(said);
  });

  it.each([
    [{ status: "applying", result: null }, "Новый заголовок отправили на сайт"],
    [{ status: "returning", result: null, reason: "not_live" }, "Сайт неделю показывал посетителям прежний"],
    [{ status: "returning", result: "worse" }, "возвращаем прежний заголовок."],
    [{ result: "worse", reason: "returned", returned: true }, "Стало хуже, вернули прежний заголовок."],
    [{ result: null, reason: "returned", returned: true }, "Вернули прежний заголовок."],
    [{ result: "worse", reason: "not_returned" }, "Стало хуже, но вернуть прежний заголовок само не вышло"],
    [{ result: null, reason: "not_returned" }, "Вернуть прежний заголовок само не вышло"],
    [{ status: "stopped", result: null, reason: "unknown" }, "два дня не дал проверить"],
    [{ status: "stopped", result: null, reason: "rolled_back", returned: true }, "вернули вручную"],
    [{ status: "stopped", result: null, reason: "no_right" }, "сняли отметку"],
    [{ result: "better" }, "Нажимают чаще"],
  ] as [Partial<ImprovedPage>, string][])("запись WordPress: без репозитория и описания: %j", (over, said) => {
    const text = improveText(page({ wordpress: true, ...over }));
    expect(text).toContain(said);
    expect(text).not.toMatch(/репозитор|описани|файл/);
  });

  it("на WordPress обещаем только заголовок и говорим, сколько страниц оставили из-за имен", async () => {
    show(demoPageImprove({ personal: 2, items: [page({ wordpress: true })] }));
    const text = (await box()).textContent!;
    expect(text).toContain("Меняем только заголовок, текст и адрес");
    expect(text).toContain("Оставили без изменений: 2 страницы");
  });

  it("ответ сервера разбирается целиком, непонятное не показываем", () => {
    const raw = demoPageImprove();
    expect(normalizePageImprove(raw)).toEqual(raw);
    const odd = normalizePageImprove({ ...raw, items: [{ ...raw.items[0], status: "новое" }, { ...raw.items[1], url: "javascript:1" }, { ...raw.items[1], result: "x", before: { shows: null, clicks: 1 } }] });
    expect(odd.items).toHaveLength(1);
    expect(odd.items[0]).toMatchObject({ result: null, before: null });
    expect(normalizePageImprove({ ...raw, counts: { total: "3", better: 2 } }).counts).toEqual({ ...NONE, better: 2 });
    expect(() => normalizePageImprove({ items: [] })).toThrow();
  });
});
