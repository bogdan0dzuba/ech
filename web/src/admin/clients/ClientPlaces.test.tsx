import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { normalizeAiPlaces as normalize } from "../../api/aiInsights";
import { ApiProvider } from "../../api/context";
import { ApiRequestError, type Api } from "../../api/types";
import { ClientPlaces } from "./ClientPlaces";
import { abroadText, askedText, CARD_TEXT, letterText, pageName, placeGroups, priceText, serviceRows } from "./placesModel";

// Ответы сервера: app/echo_api/ai_insights.py, sources и gaps
const run = (system: string, day = "2026-12-30", kind = "search") => ({ system, kind, measured_on: day, status: "done" });
const site = (domain: string, answers: number, urls: string[], over = {}) => ({ domain, class: "other", answers, questions: 1, systems: [], examples: urls.map((url) => ({ url, answers: 1 })), ...over });
const sources = (domains: unknown[], over = {}) => ({ mode: "live", panel_version: 2, runs: [run("alice"), run("perplexity")], ok_answers: 20, by_class: { own: { domains: 0, answers: 0 } }, total_domains: domains.length, domains, ...over });
const gap = (question: string, system: string, ...labels: string[]) => ({ question, system, kind: "search", ok_runs: 1, gap_runs: 1, competitors: labels.map((label) => ({ label, runs: 1, via: ["name"] })) });
const gaps = (items: unknown[] = [], competitors_listed = 2) => ({ items, competitors_listed, ok_answers: 20, gap_answers: items.length });
// app/echo_api/service_pages.py
const page = (path: string, noindex = false) => ({ url: `https://shop.ru${path}`, title: "Страница", noindex });
const service = (name: string, at: unknown = null, price: unknown = null) => ({ name, page: at, price });
const services = (rows: unknown[] = [], over = {}) => ({ source: "brief", services: rows, pages: "ok", why: null, prices_on: "2026-12-28", ...over });
const normalizeAiPlaces = (s: unknown, g: unknown, own: unknown = services()) => normalize(s, g, own);
const sitesOf = (...domains: unknown[]) => normalizeAiPlaces(sources(domains), gaps()).sites;

function show(answer: unknown, props = {}) {
  const getAiPlaces = answer instanceof Error ? vi.fn().mockRejectedValue(answer) : vi.fn().mockResolvedValue(answer);
  const onClose = vi.fn();
  render(<ApiProvider api={{ getAiPlaces } as unknown as Api}><ClientPlaces id="c1" name="shop.ru" company="Магазин" onClose={onClose} {...props} /></ApiProvider>);
  return { getAiPlaces, onClose, panel: within(screen.getByRole("region", { name: "Где появиться shop.ru" })) };
}
const clipboard = () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  return writeText;
};

describe("Где появиться: что делать с сайтом из ответа", () => {
  it("каждый сайт попадает под одно дело, сайт клиента не входит", () => {
    const { groups, closed } = placeGroups(sitesOf(
      site("2gis.ru", 5, ["https://2gis.ru/moscow/firm/1"]),
      site("vc.ru", 4, ["https://vc.ru/services/1-luchshie"]),
      site("lotos.ru", 3, ["https://lotos.ru/ceny"], { class: "competitor", competitor: "Лотос" }),
      site("shop.ru", 3, ["https://shop.ru/"], { class: "own" }),
      site("dzen.ru", 2, ["https://dzen.ru/a/1"]),
      site("otzovik.com", 2, ["https://otzovik.com/r/1"]),
      site("wikipedia.org", 1, ["https://ru.wikipedia.org/wiki/1"]),
      site("mystery.ru", 1, [], { class: "unknown" }),
    ));
    expect(groups.map((g) => [g.kind, g.rows.map((r) => r.name)])).toEqual([
      ["card", ["2ГИС"]], ["ask", ["vc.ru", "mystery.ru"]], ["rival", ["Лотос, lotos.ru"]], ["publish", ["Дзен"]], ["reviews", ["otzovik.com"]],
    ]);
    expect(closed).toEqual(["wikipedia.org"]);
  });

  it("карты и остальной Яндекс это разные места, похожий адрес площадкой не считается", () => {
    const { groups, closed } = placeGroups(sitesOf(
      site("yandex.ru", 9, ["https://yandex.ru/q/article/1"]), site("yandex.ru/maps", 3, ["https://yandex.ru/maps/org/1/"]),
      site("my2gis.ru", 1, ["https://my2gis.ru/1"]), site("nalog.gov.ru", 1, ["https://nalog.gov.ru/1"]),
    ));
    expect(groups.map((g) => [g.kind, g.rows.map((r) => [r.name, r.answers])])).toEqual([["card", [["Яндекс Карты", 3]]], ["ask", [["my2gis.ru", 1]]]]);
    expect(closed).toEqual(["прочие страницы Яндекса", "nalog.gov.ru"]);
  });

  it("конкурент записан ссылкой на соцсеть или карты: площадка остается площадкой", () => {
    const { groups } = placeGroups(sitesOf(
      site("yandex.ru/maps", 3, [], { class: "competitor", competitor: "Гвоздика" }), site("vk.com", 2, [], { class: "competitor", competitor: "Лотос" }),
    ));
    expect(groups.map((g) => [g.kind, g.rows[0].name])).toEqual([["card", "Яндекс Карты"], ["publish", "ВКонтакте"]]);
  });

  it("домен и страница буквами, чужой поддомен назван, битая кодировка не роняет экран", () => {
    expect(placeGroups(sitesOf(site("xn--e1afmkfd.xn--p1ai", 1, []))).groups[0].rows[0].name).toBe("пример.рф");
    expect(["a.ru/%D0%BE%D0%B1%D0%B7%D0%BE%D1%80/", "a.ru/", "a.ru/%E0%A4%A/x", "a.ru/p.php?id=5", "a.ru/?id=5", "blog.a.ru/1", "a.ru:8443/"].map((url) => pageName(`https://${url}`, "a.ru")))
      .toEqual(["обзор", "главная страница", "%E0%A4%A/x", "p.php?id=5", "?id=5", "blog.a.ru: 1", "a.ru:8443: главная страница"]);
  });

  it("дни замера: общий один раз, разные у каждой нейросети", () => {
    const asked = (...runs: unknown[]) => askedText(normalizeAiPlaces(sources([], { runs }), gaps()).asked);
    expect(asked(run("alice"))).toBe("Алиса AI, 30.12.2026");
    expect(asked(run("alice"), run("perplexity"), run("gigachat", "2026-12-30", "model"))).toBe("Алиса AI, Perplexity и ГигаЧат без поиска, 30.12.2026");
    expect(asked(run("alice"), run("perplexity", "2026-12-29"))).toBe("Алиса AI 30.12.2026 и Perplexity 29.12.2026");
  });

  it("письмо автору: название и сайт, без названия один сайт", () => {
    expect(letterText("Магазин", "shop.ru")).toContain("Мы Магазин, сайт shop.ru. Если");
    expect(letterText(null, "shop.ru")).toContain("Наш сайт shop.ru. Если");
  });
});

describe("Где появиться: разбор ответа", () => {
  it("открываем только обычные адреса, остальные отбрасываем", () => {
    const [row] = sitesOf(site("a.ru", 1, ["javascript:alert(1)", "https://a.ru\\@evil.ru/", "https://a.ru/x y", "http://[bad", "ftp://a.ru/1", "https://a.ru/ok"]));
    expect(row.pages).toEqual(["https://a.ru/ok"]);
  });

  it.each([
    ["нет счета ответов", { ok_answers: undefined }, {}],
    ["сайты не списком", { domains: null }, {}],
    ["нет счета сайта клиента", { by_class: {} }, {}],
    ["отрицательное число", { ok_answers: -1 }, {}],
    ["нет числа сайтов", { total_domains: undefined }, {}],
    ["вопросы не списком", {}, { items: undefined }],
    ["нет числа конкурентов", {}, { competitors_listed: undefined }],
  ])("чужой формат это сбой, а не «ничего нет»: %s", (_, s, g) => {
    expect(() => normalizeAiPlaces({ ...sources([]), ...s }, { ...gaps(), ...g })).toThrow(ApiRequestError);
  });
});

describe("Где появиться: экран", () => {
  it("после замера: дела с местами, страницы ссылками, вопросы с конкурентами", async () => {
    const { panel } = show(normalizeAiPlaces(
      sources([
        site("2gis.ru", 5, ["https://2gis.ru/moscow/firm/1"]),
        site("vc.ru", 4, ["https://vc.ru/1-luchshie", "https://vc.ru/2-obzor", "https://vc.ru/3-top"]),
        site("wikipedia.org", 1, ["https://ru.wikipedia.org/wiki/1"]),
      ], { by_class: { own: { domains: 1, answers: 2 } } }),
      gaps([gap("Кому заказать?", "alice", "Лотос"), gap("Кому заказать?", "perplexity", "Гвоздика")]),
    ));
    expect(await panel.findByText("Алиса AI и Perplexity, 30.12.2026: 20 полных ответов на вопросы по теме клиента. Его сайт среди источников в 2 ответах.")).toBeTruthy();
    const link = panel.getByRole("link", { name: "2ГИС" }) as HTMLAnchorElement;
    expect([link.href, link.target, link.rel]).toEqual(["https://2gis.ru/moscow/firm/1", "_blank", "noopener noreferrer"]);
    expect(panel.getByText("в 5 ответах")).toBeTruthy();
    // у чужих подборок видны страницы: писать надо автору каждой
    expect(panel.queryByRole("link", { name: "vc.ru" })).toBeNull();
    expect(panel.getByRole("link", { name: "2-obzor" })).toBeTruthy();
    expect(panel.queryByRole("link", { name: "3-top" })).toBeNull();
    fireEvent.click(panel.getByRole("button", { name: "Показать все: 3" }));
    expect(panel.getByRole("link", { name: "3-top" })).toBeTruthy();
    expect(panel.getByText("Лотос, Гвоздика. Алиса AI, Perplexity.")).toBeTruthy();
    expect(panel.getByText("Сюда компанию не добавить: wikipedia.org.")).toBeTruthy();
    expect(panel.queryByText(/Показаны самые частые/)).toBeNull();
    expect(panel.getByText(/не место в рейтинге/)).toBeTruthy();
  });

  it("сайта клиента среди источников нет и конкурентов нет: говорит прямо, без нулей", async () => {
    const { panel } = show(normalizeAiPlaces(sources([]), gaps([], 0)));
    expect(await panel.findByText(/Его сайта среди источников нет\./)).toBeTruthy();
    expect(panel.getByText("Других сайтов среди источников нет.")).toBeTruthy();
    expect(panel.getByText(/Конкурентов в списке клиента нет, поэтому сравнить не с кем/)).toBeTruthy();
  });

  it("конкуренты есть, а разрыва нет: это хороший ответ", async () => {
    const { panel } = show(normalizeAiPlaces(sources([]), gaps([], 3)));
    expect(await panel.findByText("Таких ответов нет.")).toBeTruthy();
  });

  it("только закрытые места: сайты есть, и список показан не весь", async () => {
    const { panel } = show(normalizeAiPlaces(sources([site("wikipedia.org", 1, [])], { total_domains: 60 }), gaps()));
    expect(await panel.findByText("Сюда компанию не добавить: wikipedia.org.")).toBeTruthy();
    expect(panel.queryByText(/Других сайтов/)).toBeNull();
    expect(panel.getByText("Показаны самые частые: 1 из 60.")).toBeTruthy();
  });

  // Пустой список замеров не значит, что замера не было: после смены вопросов прежние замеры сервер не отдает
  it.each([
    ["вопросы не утверждены", { panel_version: null, runs: [], ok_answers: 0 }, /еще не утверждены/],
    ["замеров по нынешним вопросам нет", { runs: [], ok_answers: 0 }, /на нынешние вопросы по теме клиента пока нет/],
    ["по теме клиента полных ответов нет", { ok_answers: 0 }, /на нынешние вопросы по теме клиента пока нет/],
  ])("%s: не ноль, а почему пусто и с чего начать", async (_, over, words) => {
    const { panel } = show(normalizeAiPlaces(sources([], over), gaps()));
    expect(await panel.findByText(words)).toBeTruthy();
    expect(panel.getByText("Карточка на Яндекс Картах и в 2ГИС.")).toBeTruthy();
    expect(panel.queryByText(/среди источников/)).toBeNull();
    expect(panel.queryByRole("heading", { name: "Назвали конкурентов, а клиента нет" })).toBeNull();
  });

  it("тексты копируются, отказ браузера назван", async () => {
    const write = clipboard();
    const { panel } = show(normalizeAiPlaces(sources([], { runs: [], ok_answers: 0 }), gaps()));
    fireEvent.click(await panel.findByRole("button", { name: "Скопировать инструкцию клиенту" }));
    expect(await panel.findByText("Текст скопирован.")).toBeTruthy();
    expect(write).toHaveBeenLastCalledWith(CARD_TEXT);
    fireEvent.click(panel.getByRole("button", { name: "Скопировать письмо автору" }));
    await waitFor(() => expect(write).toHaveBeenLastCalledWith(letterText("Магазин", "shop.ru")));
    write.mockRejectedValue(new Error("нельзя"));
    fireEvent.click(panel.getByRole("button", { name: "Скопировать письмо автору" }));
    expect(await panel.findByText(/Скопировать не вышло/)).toBeTruthy();
    expect(panel.queryByText("Текст скопирован.")).toBeNull();
  });

  it("сбой чтения: слова, повтор и ответ после него", async () => {
    const { getAiPlaces, panel, onClose } = show(new ApiRequestError("server_error", 500));
    expect(await panel.findByRole("alert")).toBeTruthy();
    expect(panel.queryByText(/Начните с того/)).toBeNull();
    getAiPlaces.mockResolvedValue(normalizeAiPlaces(sources([]), gaps()));
    fireEvent.click(panel.getByRole("button", { name: "Повторить" }));
    expect(await panel.findByText(/20 полных ответов/)).toBeTruthy();
    expect(panel.queryByRole("alert")).toBeNull();
    expect(getAiPlaces).toHaveBeenCalledTimes(2);
    fireEvent.click(panel.getByRole("button", { name: "Закрыть" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe("Где появиться: свои и чужие сайты", () => {
  it("соцсеть, вписанная в домены клиента, остается площадкой", () => {
    const { groups } = placeGroups(sitesOf(site("vk.com", 4, ["https://vk.com/shop"], { class: "own" }), site("shop.ru", 3, ["https://shop.ru/"], { class: "own" })));
    expect(groups.map((g) => [g.kind, g.rows.map((r) => r.name)])).toEqual([["publish", ["ВКонтакте"]]]);
  });

  it("конкурент, записанный одним доменом, не назван дважды", () => {
    const { groups } = placeGroups(sitesOf(site("lotos.ru", 1, [], { class: "competitor", competitor: "lotos.ru" }), site("pion.ru", 1, [], { class: "competitor", competitor: "Пион" })));
    expect(groups[0].rows.map((r) => r.name)).toEqual(["lotos.ru", "Пион, pion.ru"]);
  });
});

describe("Страницы услуг: чего не хватает на сайте клиента", () => {
  const own = (rows: unknown[], over = {}) => normalizeAiPlaces(sources([], { runs: [], ok_answers: 0 }), gaps(), services(rows, over));
  const price = (value: string, here: boolean, sure = true) => ({ value, own: here, sure });
  const mixed = [
    service("Диваны", page("/divany"), price("Диван: от 30 000 руб.", true)),
    service("Кровати", page("/krovati")),
    service("Матрасы"),
    service("Пуфы", page("/pufy", true), price("Пуф: от 4 000 руб.", false)),
    service("Стулья", page("/stulya"), price("Доставка: 500 руб.", true, false)),
    service("Кресла", null, price("Кресло: от 9 000 руб.", false)),
  ];

  it("у каждой услуги свое дело, готовая услуга в список дел не входит", () => {
    const { todo, ready } = serviceRows(own(mixed).services!);
    expect(todo.map((r) => [r.name, r.what])).toEqual([
      ["Кровати", "цены на странице не увидели"],
      ["Матрасы", "своей страницы не нашли; цены на сайте не увидели"],
      ["Пуфы", "страница закрыта от поиска; цена есть в другом месте сайта («Пуф: от 4 000 руб.»), добавьте ее на эту страницу"],
      ["Стулья", "цены на странице не увидели, есть похожая строка («Доставка: 500 руб.»)"],
      ["Кресла", "своей страницы не нашли; цена есть в другом месте сайта («Кресло: от 9 000 руб.»), ее можно взять для новой страницы"],
    ]);
    expect(ready.map((r) => [r.name, r.title])).toEqual([["Диваны", "Страница"]]);
  });

  it("длинную строку с ценой не показываем обрезанной", () => {
    const [row] = serviceRows(own([service("Пуфы", page("/pufy"), price("от 4 000 руб. ".repeat(20), false))]).services!).todo;
    expect(row.what).toBe("цена есть в другом месте сайта, добавьте ее на эту страницу");
  });

  it("цену просим только там, где ее нет нигде", async () => {
    const write = clipboard();
    const { panel } = show(own(mixed));
    fireEvent.click(await panel.findByRole("button", { name: "Скопировать просьбу о ценах" }));
    const text = String(write.mock.calls[0][0]);
    expect(text).toContain("На сайте shop.ru мы не увидели цену этих услуг.");
    expect(text).toContain("Кровати: от ... руб.\nМатрасы: от ... руб.\nСтулья: от ... руб.\n");
    expect(text).not.toMatch(/Диваны|Пуфы|Кресла/);
    expect(panel.getByRole("link", { name: "Кровати" }).getAttribute("href")).toBe("https://shop.ru/krovati");
    expect(panel.getByRole("link", { name: "Диваны" }).getAttribute("href")).toBe("https://shop.ru/divany");
    expect(panel.getAllByText("«Страница»").length).toBeGreaterThan(1);
    expect(panel.getByText(/Цены на сайте читали 28\.12\.2026/)).toBeTruthy();
  });

  it("в одной просьбе не больше десяти услуг", () => {
    const many = Array.from({ length: 12 }, (_, i) => service(`Услуга ${i + 1}`));
    expect(priceText(own(many).services!, "shop.ru")?.match(/от \.\.\. руб\./g)).toHaveLength(10);
    expect(priceText(own(many.slice(0, 1)).services!, "shop.ru")).toContain("цену этой услуги");
  });

  it.each([
    ["услуг не знаем", { source: "none" }, /Списка услуг нет ни в анкете, ни на сайте/],
    ["страниц не читали", { pages: "none" }, /Страницы сайта еще не прочитаны/],
  ])("%s: так и сказано, без «не нашли» и без просьбы", async (_, over, words) => {
    const { panel } = show(own([service("Матрасы")], over));
    expect(await panel.findByText(words)).toBeTruthy();
    expect(panel.queryByText(/не нашли;|не увидели/)).toBeNull();
    expect(panel.queryByRole("button", { name: "Скопировать просьбу о ценах" })).toBeNull();
  });

  it("услуги не прочитались: остальной экран на месте", async () => {
    const { panel } = show(normalizeAiPlaces(sources([]), gaps(), null));
    expect(await panel.findByText(/20 полных ответов/)).toBeTruthy();
    expect(panel.getByText(/Не удалось прочитать/)).toBeTruthy();
  });

  it("цен не читали: о них молчим, а о странице говорим", async () => {
    const { panel } = show(own([service("Матрасы"), service("Диваны", page("/divany"))], { prices_on: null, pages: "partial", why: "прочитано 5 из 90 адресов" , source: "site" }));
    expect(await panel.findByText("своей страницы не нашли.")).toBeTruthy();
    expect(panel.getByText(/Цены на сайте прочитать не удалось или их еще не читали/)).toBeTruthy();
    expect(panel.getByText(/они взяты с сайта\. Список страниц неполный: прочитано 5 из 90 адресов\./)).toBeTruthy();
    expect(panel.queryByText(/Страница с ценой есть|Диваны/)).toBeNull();
    expect(panel.queryByRole("button", { name: "Скопировать просьбу о ценах" })).toBeNull();
  });

  it("сайт не открывается у Google: подозрение, наша проверка и вопрос хостингу", async () => {
    const writeText = clipboard();
    const { panel } = show(own([], { abroad: { since: "2026-12-26", last: "2026-12-29", days: 4, opened_on: "2026-12-28" } }));
    expect(await panel.findByRole("heading", { name: "Похоже, сайт не открывается из-за границы" })).toBeTruthy();
    expect(panel.getByText(/проверяли 4 дня\. У нас сайт открылся 28.* Это подозрение/)).toBeTruthy();
    fireEvent.click(panel.getByRole("button", { name: "Скопировать вопрос хостингу" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(abroadText("shop.ru")));
  });

  it("сами с тех пор не открывали: так и сказано; признаков нет: блока нет", async () => {
    const { panel } = show(own([], { abroad: { since: "2026-12-26", last: "2026-12-29", days: 3, opened_on: null } }));
    expect(await panel.findByText(/сами его с тех пор не проверяли, сначала откройте сайт/)).toBeTruthy();
    expect(own([], { abroad: null }).abroad).toBeNull();
    expect(own([]).abroad).toBeNull();
    expect(normalizeAiPlaces(sources([]), gaps(), null).abroad).toBeNull();
  });
});
