import { act, waitFor, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, ArticleWorks, PublishedList, PublishedResults, ResultWindow } from "../api/types";
import { SessionProvider } from "../auth/session";
import { card } from "./articles/cardFixture";
import Published, { PublishedList as PublishedItems } from "./Published";

const NONE: PublishedResults = { google: "ok", min_age_days: 14, items: [] };

function show(list: PublishedList | Error, results: PublishedResults | Error = NONE, getArticleCard: unknown = vi.fn().mockResolvedValue(null), getArticleVisits: unknown = vi.fn()) {
  const listPublished = list instanceof Error ? vi.fn().mockRejectedValue(list) : vi.fn().mockResolvedValue(list);
  const listPublishedResults = results instanceof Error ? vi.fn().mockRejectedValue(results) : vi.fn().mockResolvedValue(results);
  render(
    <ApiProvider api={{ listPublished, listPublishedResults, getArticleCard, getArticleVisits } as unknown as Api}>
      <MemoryRouter><Published /></MemoryRouter>
    </ApiProvider>,
  );
}

describe("какие статьи работают лучше (Issue #2070)", () => {
  const LIST: PublishedList = { site_host: "v.example", items: [
    { article_id: "a1", title: "Цены на вентиляцию", channel: "site", manual: true, published_at: "2026-12-10T09:00:00Z", url: "https://v.example/ceny/", host: "v.example", withdrawn: false },
  ] };
  const EMPTY: ArticleWorks = { status: "ok", articles: 64, need: 20, more: [], less: [] };
  const said = async (over: Partial<ArticleWorks> | Error, off = false) => {
    const getArticleWorks = over instanceof Error ? vi.fn().mockRejectedValue(over) : vi.fn().mockResolvedValue({ ...EMPTY, ...over });
    const api = {
      listPublished: vi.fn().mockResolvedValue(LIST), getArticleCard: vi.fn(), getArticleVisits: vi.fn(),
      listPublishedResults: vi.fn().mockResolvedValue(NONE), getArticleWorks,
      me: vi.fn().mockResolvedValue({ user: {}, site: {}, client: { site_off: off } }),
    } as unknown as Api;
    const { container, unmount } = render(<ApiProvider api={api}><SessionProvider><MemoryRouter><PublishedItems tab="analytics" /></MemoryRouter></SessionProvider></ApiProvider>);
    await screen.findByText("Цены на вентиляцию");
    await waitFor(() => { expect(api.me).toHaveBeenCalled(); expect(getArticleWorks).toHaveBeenCalled(); expect(container.querySelector('[aria-busy="true"]')).toBeNull(); });
    await act(async () => {});
    const text = container.querySelector('[data-role="article-works"]')?.textContent?.trim() ?? null;
    unmount();
    return text;
  };

  it("вывод одной строкой, без чисел", async () => {
    expect(await said({ more: ["статьи с ценами"] })).toBe("У вас лучше работают статьи с ценами: будем чаще брать такие темы.");
    expect(await said({ more: ["статьи с ценами", "статьи с расчетом"], less: ["статьи на общие темы"] })).toBe(
      "У вас лучше работают статьи с ценами, статьи с расчетом: будем чаще брать такие темы. Слабее работают статьи на общие темы: будем брать их реже.");
    expect(await said({ less: ["статьи на общие темы"] })).toBe("Слабее работают статьи на общие темы: будем брать их реже.");
  });

  it("вывода нет: у каждой причины свои слова, а без Метрики и при сбое строки нет вовсе", async () => {
    expect(await said({ status: "early" })).toBe("Какие статьи работают у вас лучше, начнем сравнивать, когда 20 статей пробудут в поиске по три месяца. Пока пишем разные.");
    expect(await said({ status: "quiet" })).toBe("Какие статьи работают у вас лучше, пока не видно: людей из поиска на них мало или статьи похожи между собой. Пока пишем разные.");
    expect(await said({})).toBe("Заметной разницы между видами ваших статей пока нет. Пока пишем разные.");
    expect(await said({ status: "no_data" })).toBeNull();
    expect(await said(new Error("500"))).toBeNull();
  });

  it("сайт отключен: сказано, что видно, а новых тем не обещаем", async () => {
    expect(await said({ more: ["статьи с ценами"], less: ["статьи на общие темы"] }, true)).toBe("У вас лучше работают статьи с ценами. Слабее работают статьи на общие темы.");
    expect(await said({}, true)).toBe("Заметной разницы между видами ваших статей пока нет.");
  });

  it("на вкладке «Вышедшие» вывод не показан и не запрашивается", async () => {
    show(LIST);  // запроса getArticleWorks в этом api нет: обращение к нему уронило бы экран
    expect(await screen.findByText("Цены на вентиляцию")).toBeTruthy();
    expect(document.querySelector('[data-role="article-works"]')).toBeNull();
  });
});

describe("вышедшие материалы", () => {
  it("пусто: честное сообщение, без нулей показателей", async () => {
    show({ site_host: "v.example", items: [] });
    expect(await screen.findByText("Пока ничего не вышло")).toBeTruthy();
  });

  it("строка: дата, площадка, ссылка; позиций и трафика нет; чужая схема не ссылка", async () => {
    show({
      site_host: "v.example",
      items: [
        { article_id: "a1", title: "Расчет воздухообмена", channel: "site", manual: true, published_at: "2026-12-10T09:00:00Z", url: "https://v.example/raschet/", host: "v.example", withdrawn: false },
        { article_id: "a2", title: "Старая статья", channel: "dzen", manual: true, published_at: null, url: "javascript:alert(1)", host: null, withdrawn: true },
      ],
    });
    expect(await screen.findByText("Расчет воздухообмена")).toBeTruthy();
    expect(screen.getByText(/10\.12\.2026 · v\.example · вручную/)).toBeTruthy();
    expect(screen.getByText(/нет данных · вручную/)).toBeTruthy(); // даты нет: так и пишем
    const links = (screen.getAllByRole("link") as HTMLAnchorElement[]).filter((link) => link.href.startsWith("https://"));
    expect(links).toHaveLength(1);
    expect(links[0].href).toBe("https://v.example/raschet/");
    expect(screen.getByText("Дзен · без ссылки", { selector: "span.place-tag" })).toBeTruthy(); // метка без ссылки
    expect(screen.getByText("Снята у нас")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/позици(я|и) [0-9]|трафик: [0-9]|клики [0-9]/i);
  });

  it("блог на поддомене: в «Вышедших» только после живой проверки страницы (Issue #620), подписи «откроется позже» нет", async () => {
    show({
      site_host: "v.example",
      items: [
        { article_id: "b1", title: "Статья в блоге", channel: "site", manual: false, published_at: "2026-12-10T09:00:00Z", url: "https://blog.v.example/stat/", host: "blog.v.example", withdrawn: false, blog: true },
        { article_id: "b2", title: "Статья на сайте", channel: "site", manual: false, published_at: "2026-12-10T09:00:00Z", url: "https://v.example/stat/", host: "v.example", withdrawn: false },
      ],
    });
    expect(await screen.findByText("Статья в блоге")).toBeTruthy();
    expect(screen.queryByText(/Страница откроется после ближайшего обновления блога/)).toBeNull();
    expect(document.querySelector('a[href="https://blog.v.example/stat/"]')).toBeTruthy();
  });

  it("ошибка загрузки показана, список не выдуман", async () => {
    show(new Error("boom"));
    expect(await screen.findByText("Не удалось загрузить список")).toBeTruthy();
  });

  it("одна статья с площадками показывается одной группой; пост без сайта и снятая публикация сохраняются", async () => {
    const base = { manual: true, host: null, blog: false };
    show({ site_host: "v.example", items: [
      { ...base, article_id: "a", title: "Общий материал", channel: "site", published_at: "2026-12-01T10:00:00Z", url: "https://v.example/a", withdrawn: false },
      { ...base, article_id: "a", title: "Общий материал", channel: "tg", published_at: "2026-12-02T10:00:00Z", url: "https://t.me/example/1", withdrawn: false },
      { ...base, article_id: "b", title: "Только пост", channel: "tg", published_at: "2026-12-03T10:00:00Z", url: "https://t.me/example/2", withdrawn: false },
      { ...base, article_id: "c", title: "Снятый материал", channel: "site", published_at: "2026-12-04T10:00:00Z", url: null, withdrawn: true },
    ] });
    const title = await screen.findByRole("link", { name: "Общий материал" });
    const row = title.closest("li")!;
    expect(within(row).getByRole("link", { name: /^Открыть: Сайт/ }).getAttribute("href")).toBe("https://v.example/a");
    expect(within(row).getByRole("link", { name: /^Открыть: Telegram/ }).getAttribute("href")).toBe("https://t.me/example/1");
    expect(row.textContent).toContain("01.12.2026");
    expect(row.textContent).toContain("02.12.2026");
    expect(screen.getByText("Только пост")).toBeTruthy();
    expect(screen.getByText("Снята у нас")).toBeTruthy();
    expect(document.querySelectorAll(".arow")).toHaveLength(3);
  });

  it("фильтры площадки и даты используют данные публикации, а не статьи на сайте", async () => {
    show({ site_host: "v.example", items: [
      { article_id: "a1", title: "Материал", channel: "site", manual: true, published_at: "2026-12-10T09:00:00Z", url: "https://v.example/a", host: "v.example", withdrawn: false },
      { article_id: "a1", title: "Материал", channel: "tg", manual: true, published_at: "2026-12-12T09:00:00Z", url: "https://t.me/example/1", host: "t.me", withdrawn: false },
      { article_id: "a2", title: "Без даты", channel: "tg", manual: true, published_at: null, url: null, host: null, withdrawn: false },
    ] });
    await screen.findByText("Материал");
    expect(document.querySelectorAll(".arow")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Материал" }).getAttribute("href")).toBe("/articles/a1?section=published");
    expect(screen.getByRole("link", { name: /^Открыть: Telegram/ }).getAttribute("href")).toBe("https://t.me/example/1");
    await userEvent.click(screen.getByRole("button", { name: "Telegram 2" }));
    expect(screen.queryByRole("link", { name: /^Открыть: Сайт/ })).toBeNull();
    expect(screen.getByText("Без даты")).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Дата выхода с"), "2026-12-11");
    expect(screen.queryByText("Без даты")).toBeNull();
    expect(screen.getByText("Материал")).toBeTruthy();
    expect(screen.getByText(/Это не просмотры публикаций в каналах/)).toBeTruthy();
  });

  it("поиск, старые сначала и сброс: счетчики площадок считают разные статьи", async () => {
    const it0 = { manual: false, host: null, withdrawn: false };
    show({ site_host: "v.example", items: [
      { ...it0, article_id: "a", title: "Новая", channel: "site", published_at: "2026-12-10T09:00:00Z", url: "https://v.example/a" },
      { ...it0, article_id: "a", title: "Новая", channel: "vk", published_at: "2026-12-10T10:00:00Z", url: "https://vk.com/wall-1_1" },
      { ...it0, article_id: "b", title: "Старая", channel: "site", published_at: "2026-11-10T09:00:00Z", url: "https://v.example/b" },
    ] });
    await screen.findByText("Новая");
    const titles = () => [...document.querySelectorAll(".arow .arow-title")].map((e) => e.textContent);
    expect(screen.getByRole("button", { name: "Все площадки 2" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Сбросить фильтры" })).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("Порядок"), "old");
    expect(titles()).toEqual(["Старая", "Новая"]);
    await userEvent.type(screen.getByLabelText("Найти статью по названию"), "стар");
    expect(titles()).toEqual(["Старая"]);
    expect(screen.getByRole("button", { name: "ВКонтакте 0" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Сбросить фильтры" }));
    expect(titles()).toEqual(["Старая", "Новая"]);
  });

  it("фильтрует визиты только сайта, отличает ноль от отсутствия и не переносит число в канал", async () => {
    const items: PublishedList = { site_host: "v.example", items: [
      { article_id: "a1", title: "Сайт", channel: "site", manual: true, published_at: "2026-10-01T09:00:00Z", url: "https://v.example/a", host: "v.example", withdrawn: false },
      { article_id: "a1", title: "Канал", channel: "tg", manual: true, published_at: "2026-10-01T09:00:00Z", url: "https://v.example/a", host: "v.example", withdrawn: false },
      { article_id: "a2", title: "Ноль", channel: "site", manual: true, published_at: "2026-10-01T09:00:00Z", url: "https://v.example/b", host: "v.example", withdrawn: false },
      { article_id: "a3", title: "Неизвестно", channel: "site", manual: true, published_at: "2026-10-01T09:00:00Z", url: "https://v.example/c", host: "v.example", withdrawn: false },
    ] };
    const getVisits = vi.fn().mockResolvedValue({ status: "ok", period: "28", from: "2026-11-01", to: "2026-11-28", reason: null, items: [
      { url: "https://v.example/a", published_on: "2026-10-01", visits: 4 }, { url: "https://v.example/b", published_on: "2026-10-01", visits: 0 },
    ] });
    show(items, NONE, vi.fn(), getVisits);
    await userEvent.click(await screen.findByRole("button", { name: "Загрузить визиты" }));
    expect(await screen.findByText("Визиты из поиска: 4")).toBeTruthy();
    expect(screen.getByText("Визиты из поиска: 0")).toBeTruthy();
    expect(screen.getAllByText("Визиты из поиска: нет данных")).toHaveLength(2);
    await userEvent.selectOptions(screen.getByLabelText("Порядок"), "visits");
    expect([...document.querySelectorAll(".arow .arow-title")].map((e) => e.textContent)).toEqual(["Сайт", "Ноль", "Неизвестно"]);
    expect(screen.getByRole("link", { name: /^Открыть: Telegram/ })).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Минимум визитов"), "0");
    expect(screen.queryByRole("link", { name: /^Открыть: Telegram/ })).toBeNull();
    expect(screen.getByText("Ноль")).toBeTruthy();
    expect(screen.queryByText("Неизвестно")).toBeNull();
    expect(getVisits).toHaveBeenCalledWith("28");
  });

  it("период после выхода и общие даты визитов независимы, сброс возвращает все площадки", async () => {
    const getVisits = vi.fn().mockImplementation(async (period) => ({
      period, status: "ok", from: period === "28" ? "2026-11-01" : "2026-08-31", to: "2026-11-28", items: [],
    }));
    show({ site_host: "example.test", items: [
      { article_id: "a1", title: "Текст", channel: "site", manual: false, published_at: "2026-10-01T10:00:00Z", url: "https://example.test/a", host: "example.test", withdrawn: false },
    ] }, NONE, vi.fn(), getVisits);
    const search = await screen.findByRole("group", { name: "Показы и переходы из поиска" });
    await userEvent.click(within(search).getByRole("button", { name: "7 дней" }));
    expect(getVisits).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Загрузить визиты" }));
    expect(await screen.findByText("Визиты с 01.11.2026 по 28.11.2026.")).toBeTruthy();
    await userEvent.selectOptions(screen.getByLabelText("Период визитов"), "90");
    expect(await screen.findByText("Визиты с 31.08.2026 по 28.11.2026.")).toBeTruthy();
    expect(within(search).getByRole("button", { name: "7 дней" }).getAttribute("aria-pressed")).toBe("true");
    await userEvent.type(screen.getByLabelText("Дата выхода с"), "2026-12-01");
    expect(screen.queryByText("Текст")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Сбросить фильтры" }));
    expect(screen.getByText("Текст")).toBeTruthy();
    expect(getVisits.mock.calls).toEqual([["28"], ["90"]]);
  });

  it("фильтрует дату по Москве, сохраняя дату снимка UTC для визитов", async () => {
    const url = "https://v.example/late";
    show({ site_host: "v.example", items: [
      { article_id: "a1", title: "Ночная статья", channel: "site", manual: true, published_at: "2026-12-10T21:30:00Z", url, host: "v.example", withdrawn: false },
    ] }, NONE, vi.fn(), vi.fn().mockResolvedValue({
      status: "ok", period: "28", from: "2026-12-01", to: "2026-12-28", reason: null,
      items: [{ article_id: "a1", url, published_on: "2026-12-10", visits: 4 }],
    }));
    await screen.findByText("Ночная статья");
    expect(screen.getByText(/11\.12\.2026/)).toBeTruthy();
    await userEvent.type(screen.getByLabelText("Дата выхода с"), "2026-12-11");
    await userEvent.type(screen.getByLabelText("Дата выхода по"), "2026-12-11");
    await userEvent.click(screen.getByRole("button", { name: "Загрузить визиты" }));
    expect(await screen.findByText("Визиты из поиска: 4")).toBeTruthy();
  });

  it("при сбое визитов не выдает отсутствие публикаций и позволяет повторить", async () => {
    const url = "https://v.example/a";
    const visits = vi.fn().mockRejectedValueOnce(new Error("boom")).mockResolvedValueOnce({
      status: "ok", period: "28", from: "2026-12-01", to: "2026-12-28", reason: null,
      items: [{ article_id: "a1", url, published_on: "2026-12-10", visits: 2 }],
    });
    show({ site_host: "v.example", items: [
      { article_id: "a1", title: "Статья", channel: "site", manual: true, published_at: "2026-12-10T09:00:00Z", url, host: "v.example", withdrawn: false },
    ] }, NONE, vi.fn(), visits);
    await userEvent.click(await screen.findByRole("button", { name: "Загрузить визиты" }));
    await screen.findByText("Не удалось загрузить визиты.");
    await userEvent.type(screen.getByLabelText("Минимум визитов"), "1");
    expect(screen.queryByText("По выбранным условиям публикаций нет.")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Повторить загрузку визитов" }));
    expect(await screen.findByText("Визиты из поиска: 2")).toBeTruthy();
    expect(visits).toHaveBeenCalledTimes(2);
  });

  it("показывает ошибку обратного диапазона дат", async () => {
    show({ site_host: "v.example", items: [
      { article_id: "a1", title: "Статья", channel: "site", manual: true, published_at: "2026-12-10T09:00:00Z", url: "https://v.example/a", host: "v.example", withdrawn: false },
    ] });
    await screen.findByRole("link", { name: "Статья" });
    await userEvent.type(screen.getByLabelText("Дата выхода с"), "2026-12-12");
    await userEvent.type(screen.getByLabelText("Дата выхода по"), "2026-12-10");
    expect(screen.getByRole("alert").textContent).toContain("Дата начала");
    expect(screen.queryByText("По выбранным условиям публикаций нет.")).toBeNull();
  });

  it("не присваивает визиты другому материалу по совпадающему адресу и дате", async () => {
    const base = { channel: "site", manual: true, published_at: "2026-10-01T09:00:00Z", url: "https://v.example/shared", host: "v.example", withdrawn: false };
    show({ site_host: "v.example", items: [{ ...base, article_id: "a1", title: "Первая" }, { ...base, article_id: "a2", title: "Вторая" }] }, NONE, vi.fn(), vi.fn().mockResolvedValue({ status: "ok", period: "28", from: "2026-11-01", to: "2026-11-28", reason: null, items: [{ article_id: "a1", url: base.url, published_on: "2026-10-01", visits: 4 }] }));
    await userEvent.click(await screen.findByRole("button", { name: "Загрузить визиты" }));
    expect(await screen.findAllByText("Визиты из поиска: нет данных")).toHaveLength(2);
    expect(screen.queryByText("Визиты из поиска: 4")).toBeNull();
  });

  it("при известном идентификаторе не показывает визиты чужой статьи", async () => {
    const base = { channel: "site", manual: true, published_at: "2026-10-01T09:00:00Z", url: "https://v.example/a", host: "v.example", withdrawn: false };
    show({ site_host: "v.example", items: [{ ...base, article_id: "a1", title: "Статья" }] }, NONE, vi.fn(), vi.fn().mockResolvedValue({ status: "ok", period: "28", from: "2026-11-01", to: "2026-11-28", reason: null, items: [{ article_id: "a2", url: base.url, published_on: "2026-10-01", visits: 4 }] }));
    await userEvent.click(await screen.findByRole("button", { name: "Загрузить визиты" }));
    expect(await screen.findByText("Визиты из поиска: нет данных")).toBeTruthy();
  });

  describe("результаты по статье (Issue #453, #865)", () => {
    const base = { source: "Google Search Console", fetched_at: null, impressions: null, clicks: null, ctr: null, position: null };
    const win = (status: ResultWindow["status"], from: string, to: string, extra: Partial<ResultWindow> = {}): ResultWindow => ({ ...base, status, from, to, ...extra });
    const list: PublishedList = {
      site_host: "v.example",
      items: [{ article_id: "a1", title: "Расчет воздухообмена", channel: "site", manual: false, published_at: "2026-11-20T09:00:00Z", url: "https://v.example/raschet/", host: "v.example", withdrawn: false }],
    };
    const item = (over: Record<string, unknown> = {}) => ({
      publication_id: "p1", article_id: "a1", url: "https://v.example/raschet/", published_on: "2026-11-20", age_days: 25, too_early: false,
      indexing: { source: "Яндекс Вебмастер", state: "in_search" as const, checked_at: "2026-12-15T06:00:00Z" },
      windows: {
        before7: win("no_rows", "2026-11-13", "2026-11-19", { fetched_at: "2026-12-12T06:00:00Z" }),
        after7: win("ok", "2026-11-20", "2026-11-26", { impressions: 1200, clicks: 36, ctr: 3, position: 9.4, fetched_at: "2026-12-12T06:00:00Z" }),
        before28: win("no_rows", "2026-10-23", "2026-11-19"),
        after28: win("pending", "2026-11-20", "2026-12-17", { ready_on: "2026-12-21" }),
      },
      ...over,
    });
    const tile = (metric: string) => document.querySelector(`[data-metric="${metric}"]`)!.textContent!;

    it("список: за 28 дней данные еще ждем (слова, не нули), за 7 дней числа с позицией; итоги не складывают системы", async () => {
      show(list, { google: "ok", min_age_days: 14, items: [item()] });
      await screen.findByText("Расчет воздухообмена");
      expect((await screen.findAllByText(/ждем до 21\.12\.2026/)).length).toBe(1); // 28 дней по умолчанию, причина одна на три столбца
      expect(tile("impressions")).toContain("нет данных");
      expect(tile("yandex-index")).toContain("1 из 1");
      await userEvent.click(screen.getByRole("button", { name: "7 дней" }));
      const row = document.querySelector(".arow")!;
      expect(row.textContent).toMatch(/1\s200/);
      expect(row.textContent).toMatch(/36/);
      expect(row.textContent).toMatch(/9,4/);
      expect(tile("impressions")).toMatch(/1\s200/);
      expect(tile("impressions")).toContain("статей с готовыми данными: 1 из 1");
      expect(tile("clicks")).toContain("36");
      expect(document.body.textContent).not.toMatch(/показы 0\b| 0 показов/);
    });

    it("рано судить: в клетках и итогах слова, а не нули", async () => {
      const w = (from: string, to: string) => win("too_early", from, to);
      show(list, { google: "ok", min_age_days: 14, items: [item({ age_days: 5, too_early: true, windows: {
        before7: w("2026-12-03", "2026-12-09"), after7: w("2026-12-10", "2026-12-16"), before28: w("2026-11-12", "2026-12-09"), after28: w("2026-12-10", "2026-12-27") } })] });
      await screen.findByText("Расчет воздухообмена");
      expect(screen.getAllByText("рано судить").length).toBe(1);
      expect(tile("impressions")).toContain("нет данных");
      expect(tile("clicks")).toContain("нет данных");
    });

    it("Google не подключен: причина названа один раз, клетки без чисел; Яндекс без данных не выдуман", async () => {
      const off = (from: string, to: string) => win("unavailable", from, to, { reason: "not_connected" });
      show(list, { google: "not_connected", min_age_days: 14, items: [item({ indexing: { source: "Яндекс Вебмастер", state: null, checked_at: null }, windows: {
        before7: off("2026-11-13", "2026-11-19"), after7: off("2026-11-20", "2026-11-26"), before28: off("2026-10-23", "2026-11-19"), after28: off("2026-11-20", "2026-12-17") } })] });
      await screen.findByText("Расчет воздухообмена");
      expect(await screen.findByText(/Google: не подключено\. Чисел по этой системе пока нет/)).toBeTruthy();
      expect(tile("yandex-index")).toContain("нет данных");
      expect(tile("impressions")).toContain("Google: не подключено");
    });

    it("Яндекс: отдельные числа из Вебмастера, не сумма с Google", async () => {
      const y = (extra: Record<string, unknown>) => ({ ...win("ok", "2026-11-20", "2026-11-26"), source: "Яндекс Вебмастер", ...extra, status: (extra.status ?? "ok") as never }) as never;
      show(list, { google: "ok", yandex: "ok", min_age_days: 14, items: [item({ yandex_windows: { after7: y({ impressions: 96, clicks: 4, position: 8.1 }), after28: y({ status: "pending", ready_on: "2026-12-30" }) } })] });
      await screen.findByText("Расчет воздухообмена");
      await userEvent.click(screen.getByRole("button", { name: "Яндекс" }));
      await userEvent.click(screen.getByRole("button", { name: "7 дней" }));
      expect(tile("impressions")).toContain("Показы Яндекс");
      expect(tile("impressions")).toContain("96");
      expect(tile("clicks")).toContain("4");
      expect(document.querySelector(".arow")!.textContent).toMatch(/8,1/);
    });

    it("Яндекс не собирается: переключателя нет, колонки и итоги названы Google, состояние в поиске Яндекса осталось", async () => {
      show(list, { google: "ok", yandex: "not_collected", min_age_days: 14, items: [item()] }, vi.fn().mockResolvedValue({ ...card(), results: { ...card().results, google: "ok", yandex: "not_collected" } }));
      await screen.findByText("Расчет воздухообмена");
      await waitFor(() => expect(tile("impressions")).toContain("Показы Google"));
      expect(screen.queryByRole("group", { name: "Система поиска" })).toBeNull();
      expect(tile("yandex-index")).toContain("В поиске Яндекса");
      expect([...document.querySelectorAll(".arow-head span")].map((e) => e.textContent)).toEqual(["Статья", "В Яндексе", "Показы Google", "Переходы Google", "Позиция Google", ""]);
      expect([...document.querySelectorAll(".arow-line .arow-cell")].map((e) => e.getAttribute("data-label"))).toEqual(["В Яндексе", "Показы, переходы, позиция Google"]);
      await userEvent.click(screen.getByRole("button", { name: "7 дней" }));
      expect([...document.querySelectorAll(".arow-line .arow-cell")].map((e) => e.getAttribute("data-label"))).toEqual(["В Яндексе", "Показы Google", "Переходы Google", "Позиция Google"]);
      await userEvent.click(screen.getByRole("button", { name: /Подробнее/ }));
      await screen.findByRole("region", { name: "В поиске: показы и переходы" });
      expect(screen.queryByRole("group", { name: "Система поиска" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Яндекс" })).toBeNull();
    });

    it("нет результатов по статье и сбой загрузки результатов не прячут сам список", async () => {
      show(list, NONE);
      expect(await screen.findByText("Расчет воздухообмена")).toBeTruthy();
      expect(document.querySelector(".arow")!.textContent).toContain("нет данных");
    });

    it("сбой результатов: список виден, есть повтор", async () => {
      show(list, new Error("boom"));
      expect(await screen.findByText("Расчет воздухообмена")).toBeTruthy();
      expect(await screen.findByText(/Результаты не загрузились/)).toBeTruthy();
      expect(tile("yandex-index")).toContain("результаты не загрузились");
      expect(screen.getByRole("button", { name: "Повторить" })).toBeTruthy();
    });

    it("снятая статья и канал не сайта: чисел у них не бывает, ячеек нет, строка на месте", async () => {
      show({ site_host: "v.example", items: [
        { ...list.items[0], article_id: "w1", withdrawn: true },
        { ...list.items[0], article_id: "d1", channel: "dzen", manual: true },
      ] }, NONE);
      expect(await screen.findAllByText("Расчет воздухообмена")).toHaveLength(2);
      expect(document.querySelectorAll(".arow-line .arow-cell")).toHaveLength(0);
      expect(screen.getAllByRole("button", { name: /Подробнее/ })).toHaveLength(2);
      expect(tile("published")).toContain("2");
    });

    it("числа есть не у всех трех показателей: ячейки раздельные, у каждой своя подпись", async () => {
      const w = win("ok", "2026-11-20", "2026-12-17", { impressions: 1200, clicks: 36, position: null, fetched_at: "2026-12-18T06:00:00Z" });
      show(list, { google: "ok", min_age_days: 14, items: [item({ windows: { ...item().windows, after28: w } })] });
      await screen.findByText("Расчет воздухообмена");
      await waitFor(() => expect(document.querySelector('.arow-cell[data-label="Показы Google"]')?.textContent).toMatch(/1\s200/));
      expect(document.querySelector('.arow-cell[data-label="Переходы Google"]')!.textContent).toContain("36");
      expect(document.querySelector('.arow-cell[data-label="Позиция Google"]')!.textContent).toBe("нет данных");
      expect(document.querySelector(".arow-three")).toBeNull();
    });

    it("одна причина на три показателя занимает на компьютере все три столбца", async () => {
      show(list, { google: "ok", min_age_days: 14, items: [item()] });
      expect((await screen.findByText(/ждем до 21\.12\.2026/)).closest(".arow-cell")!.className).toContain("arow-three");
    });

    it("«Итоги выше по всем публикациям» только при включенном фильтре", async () => {
      show(list, { google: "ok", min_age_days: 14, items: [item()] });
      await screen.findByText("Расчет воздухообмена");
      const note = () => screen.queryByText(/Итоги выше по всем публикациям/);
      expect(note()).toBeNull();
      const search = screen.getByRole("searchbox", { name: "Найти статью по названию" });
      await userEvent.type(search, "расчет");
      expect(note()).toBeTruthy();
      await userEvent.clear(search);
      expect(note()).toBeNull();
    });

    it("режим поддержки: числа Google скрыты и так названы, не «нет данных»", async () => {
      const hid = (from: string, to: string) => win("support_hidden", from, to);
      show(list, { google: "ok", min_age_days: 14, items: [item({ windows: {
        before7: hid("2026-11-13", "2026-11-19"), after7: hid("2026-11-20", "2026-11-26"), before28: hid("2026-10-23", "2026-11-19"), after28: hid("2026-11-20", "2026-12-17") } })] });
      await screen.findByText("Расчет воздухообмена");
      expect((await screen.findAllByText("видит только тот, кто ведет сайт")).length).toBe(2); // строка статьи и плитка
      expect(tile("impressions")).toContain("видит только тот, кто ведет сайт"); // причина названа верно, не «данные появятся»
      expect(tile("impressions")).not.toContain("данные появятся");
    });

    it("порядок: по переходам сначала статья с большим числом, без данных в конце", async () => {
      const two: PublishedList = { site_host: "v.example", items: [
        { ...list.items[0], article_id: "a1", title: "Первая без чисел" },
        { ...list.items[0], article_id: "a2", title: "Вторая с числами", url: "https://v.example/b/" },
      ] };
      show(two, { google: "ok", min_age_days: 14, items: [
        item({ article_id: "a1", windows: { ...item().windows, after28: win("pending", "2026-11-20", "2026-12-17", { ready_on: "2026-12-21" }) } }),
        item({ article_id: "a2", url: "https://v.example/b/", windows: { ...item().windows, after28: win("ok", "2026-11-20", "2026-12-17", { impressions: 50, clicks: 7, position: 12.2 }) } }),
      ] });
      await screen.findByText("Первая без чисел");
      await userEvent.selectOptions(screen.getByLabelText("Порядок"), "clicks");
      const titles = [...document.querySelectorAll(".arow .arow-title")].map((e) => e.textContent);
      expect(titles).toEqual(["Вторая с числами", "Первая без чисел"]);
    });

    it("не переносит показатели на другой адрес той же статьи", async () => {
      show(list, { google: "ok", min_age_days: 14, items: [item({ url: "https://v.example/other/" })] });
      await screen.findByText("Расчет воздухообмена");
      expect(document.querySelector(".arow")!.textContent).toContain("нет данных");
      expect(tile("impressions")).toContain("нет данных");
    });

    it("«Вышло статей» считает разные статьи, а не публикации по каналам; карточка берет систему из списка", async () => {
      const two: PublishedList = { site_host: "v.example", items: [
        list.items[0], { ...list.items[0], channel: "dzen", manual: true },
      ] };
      show(two, { google: "ok", yandex: "ok", min_age_days: 14, items: [item()] }, vi.fn().mockResolvedValue(card()));
      await screen.findByText("Расчет воздухообмена");
      expect(tile("published")).toMatch(/^Вышло статей1/);
      await userEvent.click(screen.getByRole("button", { name: "Яндекс" }));
      await userEvent.click(screen.getAllByRole("button", { name: /Подробнее/ })[0]);
      await screen.findByRole("region", { name: "В поиске: показы и переходы" });
      const sys = within(document.querySelector(".arow-detail") as HTMLElement).getByRole("group", { name: "Система поиска" });
      expect(within(sys).getByRole("button", { name: "Яндекс" }).getAttribute("aria-pressed")).toBe("true");
    });

    it("подробности по запросу: карточка грузится только после нажатия", async () => {
      const getArticleCard = vi.fn().mockResolvedValue(card());
      show(list, { google: "ok", min_age_days: 14, items: [item()] }, getArticleCard);
      await screen.findByText("Расчет воздухообмена");
      expect(getArticleCard).not.toHaveBeenCalled();
      await userEvent.click(screen.getByRole("button", { name: /Подробнее/ }));
      await vi.waitFor(() => expect(getArticleCard).toHaveBeenCalledWith("a1"));
      expect(screen.getByRole("button", { name: /Свернуть/ }).getAttribute("aria-expanded")).toBe("true");
    });
  });
});
