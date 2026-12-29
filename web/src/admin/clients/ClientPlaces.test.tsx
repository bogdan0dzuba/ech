import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { normalizeAiPlaces } from "../../api/aiInsights";
import { ApiProvider } from "../../api/context";
import { ApiRequestError, type Api } from "../../api/types";
import { ClientPlaces } from "./ClientPlaces";
import { askedText, CARD_TEXT, letterText, pageName, placeGroups } from "./placesModel";

// Ответы сервера: app/echo_api/ai_insights.py, sources и gaps
const run = (system: string, day = "2026-12-30", kind = "search") => ({ system, kind, measured_on: day, status: "done" });
const site = (domain: string, answers: number, urls: string[], over = {}) => ({ domain, class: "other", answers, questions: 1, systems: [], examples: urls.map((url) => ({ url, answers: 1 })), ...over });
const sources = (domains: unknown[], over = {}) => ({ mode: "live", panel_version: 2, runs: [run("alice"), run("perplexity")], ok_answers: 20, by_class: { own: { domains: 0, answers: 0 } }, total_domains: domains.length, domains, ...over });
const gap = (question: string, system: string, ...labels: string[]) => ({ question, system, kind: "search", ok_runs: 1, gap_runs: 1, competitors: labels.map((label) => ({ label, runs: 1, via: ["name"] })) });
const gaps = (items: unknown[] = [], competitors_listed = 2) => ({ items, competitors_listed, ok_answers: 20, gap_answers: items.length });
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
