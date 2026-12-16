import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, PublishedList, PublishedResults, ResultWindow } from "../api/types";
import Published from "./Published";

const NONE: PublishedResults = { google: "ok", min_age_days: 14, items: [] };

function show(list: PublishedList | Error, results: PublishedResults | Error = NONE) {
  const listPublished = list instanceof Error ? vi.fn().mockRejectedValue(list) : vi.fn().mockResolvedValue(list);
  const listPublishedResults = results instanceof Error ? vi.fn().mockRejectedValue(results) : vi.fn().mockResolvedValue(results);
  render(
    <ApiProvider api={{ listPublished, listPublishedResults } as unknown as Api}>
      <MemoryRouter><Published /></MemoryRouter>
    </ApiProvider>,
  );
}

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
    expect(screen.getByText(/10\.12\.2026 · Сайт · v\.example · вручную/)).toBeTruthy();
    expect(screen.getByText(/нет данных · Дзен · вручную/)).toBeTruthy(); // даты нет: так и пишем
    const links = screen.getAllByRole("link") as HTMLAnchorElement[];
    expect(links).toHaveLength(1);
    expect(links[0].href).toBe("https://v.example/raschet/");
    expect(screen.getByText("Ссылка не указана")).toBeTruthy();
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
    expect(screen.getByText("https://blog.v.example/stat/")).toBeTruthy();
  });

  it("ошибка загрузки показана, список не выдуман", async () => {
    show(new Error("boom"));
    expect(await screen.findByText("Не удалось загрузить список")).toBeTruthy();
  });

  describe("результаты по статье (Issue #453)", () => {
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

    it("числа с периодом, источником и датой; нет данных и ожидание словами, не нулями; обновления поиска отмечены", async () => {
      show(list, { google: "ok", min_age_days: 14, items: [item()] });
      expect(await screen.findByText("Результаты")).toBeTruthy();
      expect(screen.getByText(/Яндекс:/).parentElement!.textContent).toMatch(/в поиске \(проверено 15\.12\.2026\)/);
      expect(screen.getByText(/показы 1 200 · клики 36 · доля кликов 3,00% · средняя позиция 9,4/)).toBeTruthy();
      expect(screen.getAllByText("Google не вернул данных за этот период")).toHaveLength(2);
      expect(screen.getByText(/Ждем окончательных данных, будут с 21\.12\.2026/)).toBeTruthy();
      expect(screen.getByText(/Числа из Google Search Console, получены 12\.12\.2026/)).toBeTruthy();
      expect(screen.getByText(/Это наблюдение, а не вывод о причине/)).toBeTruthy();
      // ноябрьское обновление Google (10-24.11.2026) попадает в период статьи
      expect(screen.getByText(/Ноябрьское обновление основного алгоритма Google/)).toBeTruthy();
      expect(screen.getByRole("link", { name: "Справочник обновлений" })).toBeTruthy();
      expect(document.body.textContent).not.toMatch(/ — 0 | 0 показов|показы 0\b/);
    });

    it("рано судить: чисел нет вообще, срок назван", async () => {
      const w = (from: string, to: string) => win("too_early", from, to);
      show(list, { google: "ok", min_age_days: 14, items: [item({ age_days: 5, too_early: true, windows: {
        before7: w("2026-12-03", "2026-12-09"), after7: w("2026-12-10", "2026-12-16"), before28: w("2026-11-12", "2026-12-09"), after28: w("2026-12-10", "2026-12-27") } })] });
      expect(await screen.findByText(/Рано судить: с выхода прошло 5 дней\. Числа покажем через 14 дней после выхода, с 04\.12\.2026/)).toBeTruthy();
      expect(screen.queryByText(/первые дни это обычно/)).toBeNull(); // индексации нет данных: оговорка только у «не найдена»
      expect(screen.queryByLabelText("Показы и клики по периодам")).toBeNull();
    });

    it("Google не подключен: причина и ссылка на подключение; Яндекс без данных не выдуман", async () => {
      const off = (from: string, to: string) => win("unavailable", from, to, { reason: "not_connected" });
      show(list, { google: "not_connected", min_age_days: 14, items: [item({ indexing: { source: "Яндекс Вебмастер", state: null, checked_at: null }, windows: {
        before7: off("2026-11-13", "2026-11-19"), after7: off("2026-11-20", "2026-11-26"), before28: off("2026-10-23", "2026-11-19"), after28: off("2026-11-20", "2026-12-17") } })] });
      expect(await screen.findAllByText("Google не подключен")).toHaveLength(4);
      expect(screen.getByText(/нет данных о странице в поиске/)).toBeTruthy();
      expect(screen.getByRole("link", { name: "подключите Google Search Console" }).getAttribute("href")).toBe("/connect");
    });

    it("нет результатов по статье и сбой загрузки результатов не прячут сам список", async () => {
      show(list, NONE);
      expect(await screen.findByText("Расчет воздухообмена")).toBeTruthy();
      expect(screen.getByText(/Результатов пока нет/)).toBeTruthy();
    });

    it("сбой результатов: список виден, есть повтор", async () => {
      show(list, new Error("boom"));
      expect(await screen.findByText("Расчет воздухообмена")).toBeTruthy();
      expect(await screen.findByText(/Результаты не загрузились/)).toBeTruthy();
      expect(screen.getByRole("button", { name: "Повторить" })).toBeTruthy();
    });

    it("снятая статья и канал не сайта результатов не получают", async () => {
      show({ site_host: "v.example", items: [
        { ...list.items[0], article_id: "w1", withdrawn: true },
        { ...list.items[0], article_id: "d1", channel: "dzen", manual: true },
      ] }, NONE);
      expect(await screen.findAllByText("Расчет воздухообмена")).toHaveLength(2);
      expect(screen.queryByText("Результаты")).toBeNull();
    });

    it("оговорка про первые дни только у новой страницы; в поддержке Google «скрыто», а не «нет данных»", async () => {
      const gone = { source: "Яндекс Вебмастер", state: "not_in_search" as const, checked_at: "2026-12-15T06:00:00Z" };
      show(list, { google: "ok", min_age_days: 14, items: [item({ indexing: gone })] });
      expect(await screen.findByText(/в поиске не найдена \(проверено 15\.12\.2026\)$/)).toBeTruthy(); // 25 дней: без оговорки
      expect(screen.queryByText(/первые дни это обычно/)).toBeNull();
    });

    it("режим поддержки: числа скрыты и так названы", async () => {
      const hid = (from: string, to: string) => win("support_hidden", from, to);
      show(list, { google: "ok", min_age_days: 14, items: [item({ windows: {
        before7: hid("2026-11-13", "2026-11-19"), after7: hid("2026-11-20", "2026-11-26"), before28: hid("2026-10-23", "2026-11-19"), after28: hid("2026-11-20", "2026-12-17") } })] });
      expect(await screen.findByText("скрыто в режиме поддержки")).toBeTruthy();
      expect(screen.queryByText(/показов по странице пока нет данных/)).toBeNull();
    });
  });
});
