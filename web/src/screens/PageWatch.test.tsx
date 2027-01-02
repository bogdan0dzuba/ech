import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { normalizePageWatch } from "../api/client";
import { ApiProvider } from "../api/context";
import { demoPageWatch } from "../api/mockPageWatch";
import { ApiRequestError, type Api, type Me, type PageWatch } from "../api/types";
import { SessionProvider } from "../auth/session";
import { PageWatchPanel, sharePct } from "./PageWatch";

const on = { enabled: true, hold_new: true, decided: [] };

function show(first: PageWatch, role: "owner" | "member" = "owner", over: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn(async () => ({ user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true }, client: { id: "p", name: "Сайт", slug: "site" }, membership_role: role, platform_role: "client", admin_sections: [], connections: [], site: null }) as unknown as Me),
    getPageWatch: vi.fn(async () => first),
    savePageWatch: vi.fn(async (i) => demoPageWatch(true, { ...i, enabled: i.enabled ?? first.enabled, decided: [] })),
    decidePage: vi.fn(async (i) => demoPageWatch(true, { ...on, decided: i.status ? [i] : [] })),
    ...over,
  };
  render(<MemoryRouter><ApiProvider api={api as unknown as Api}><SessionProvider><PageWatchPanel /></SessionProvider></ApiProvider></MemoryRouter>);
  return api;
}

describe("Страницы в поиске", () => {
  it("выключено: владелец включает проверку вместе с запретом новых статей", async () => {
    const api = show(demoPageWatch(true, { enabled: false, hold_new: false, decided: [] }));
    const button = await screen.findByRole("button", { name: "Включить проверку" });
    expect(screen.getByText(/Echo AI сам остановит новые статьи, если в индексе Google меньше 60% страниц/)).toBeTruthy();
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false);
    expect(screen.getByText(/статьи стоят и тогда, когда доля неизвестна/)).toBeTruthy();
    fireEvent.click(screen.getByRole("checkbox"));
    expect(screen.getByText(/будет хранить состояние, показы и клики Google по всем страницам/)).toBeTruthy();
    fireEvent.click(button);
    await waitFor(() => expect(api.savePageWatch).toHaveBeenCalledWith({ enabled: true, hold_new: true }));
    expect(await screen.findByText("45%")).toBeTruthy();
    expect(document.querySelector('[data-role="hold"]')?.textContent).toContain("Новые статьи не выходят");
  });

  it("выключена не человеком: включится сама, просить некого", async () => {
    const api = show(demoPageWatch(true, undefined));
    expect(await screen.findByText(/Включится сама в ближайшие сутки/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Включить проверку" })).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "Не включать" }));
    await waitFor(() => expect(api.savePageWatch).toHaveBeenCalledWith({ enabled: false, hold_new: false }));
    await waitFor(() => expect(screen.queryByText(/Включится сама/)).toBeNull());
  });

  it("включится сама: участник отказаться не может", async () => {
    show(demoPageWatch(true, undefined), "member");
    await screen.findByText(/Включится сама в ближайшие сутки/);
    expect(screen.queryByRole("button", { name: "Не включать" })).toBeNull();
  });

  it("причины Google и Яндекса названы словами, Яндекс виден и без Google", async () => {
    show(demoPageWatch(true, on));
    const box = () => document.querySelector('[data-role="search-problems"]')?.textContent ?? "";
    await screen.findByText("Что мешает страницам попасть в поиск");
    expect(box()).toContain("Google: Google еще не прочитал страницу, страниц: 41");
    expect(box()).toContain("Яндекс: Сайт отвечает медленно");
    cleanup();
    show(demoPageWatch(false, undefined));
    await screen.findByText("Что мешает страницам попасть в поиск");
    expect(box()).not.toContain("Google:");
  });

  it("причина нашей проверки подписана своим именем и видна без Google", async () => {
    show(normalizePageWatch({ ...demoPageWatch(false, undefined), problems: [
      { engine: "site", code: "noindex", title: "Страница закрыта", text: "Снимите запрет.", pages: 2, since: null, seen: null },
      { engine: "site", code: "sitemap", title: "Карта сайта не открывается", text: "", pages: null, since: null, seen: null },
    ] }));
    await screen.findByText("Что мешает страницам попасть в поиск");
    const said = document.querySelector('[data-role="search-problems"]')?.textContent ?? "";
    expect(said).toContain("Наша проверка: Страница закрыта, страниц: 2");
    expect(said).toContain("Наша проверка: Карта сайта не открывается");
  });

  it("мертвая ссылка: видно, на какой странице стоит и куда ведет", async () => {
    show(normalizePageWatch({ ...demoPageWatch(false, undefined), problems: [
      { engine: "site", code: "dead_link", title: "Ссылки в никуда", text: "", pages: 1, since: null, seen: null, links: [{ page: "https://site.ru/a", to: ["https://site.ru/net", 5] }, { page: "https://site.ru/b" }, "мусор"] },
    ] }));
    expect((await screen.findByText(/Где стоят ссылки \(1\)/)).parentElement?.textContent).toContain("https://site.ru/a ведет на https://site.ru/net");
    expect(screen.queryByText("https://site.ru/b")).toBeNull();
  });

  it("причин нет: заголовка тоже нет; ответ старого сервера без причин читается", async () => {
    const old: Record<string, unknown> = { ...demoPageWatch(true, on) };
    delete old.problems;
    delete old.starts_itself;
    const w = normalizePageWatch(old);
    expect([w.problems, w.starts_itself]).toEqual([[], false]);
    expect(normalizePageWatch({ ...old, problems: [{ engine: "bing", title: "x" }, { engine: "google" }, { engine: "yandex", title: "Т", pages: "много" }] }).problems)
      .toEqual([{ engine: "yandex", code: "", title: "Т", text: "", pages: null, since: null, seen: null, links: [] }]);
    show(w);
    await screen.findByText("45%");
    expect(screen.queryByText("Что мешает страницам попасть в поиск")).toBeNull();
  });

  it("без Google и не владельцу кнопки нет", async () => {
    show(demoPageWatch(false, undefined));
    expect(await screen.findByText(/Google Search Console не подключен/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Включить проверку" })).toBeNull();
  });

  it("участник видит очередь, но настройки не меняет", async () => {
    show(demoPageWatch(true, on), "member");
    expect(await screen.findByText("Слить с похожей")).toBeTruthy();
    expect((await screen.findAllByRole("button", { name: "В работу", hidden: true })).length).toBe(5);
    expect(screen.queryByRole("button", { name: "Выключить проверку" })).toBeNull();
  });

  it("запрет остается виден и снимается, когда проверка выключена", async () => {
    const api = show(demoPageWatch(false, { ...on, enabled: false }));
    fireEvent.click(await screen.findByRole("button", { name: "Снять запрет" }));
    await waitFor(() => expect(api.savePageWatch).toHaveBeenCalledWith({ hold_new: false }));
  });

  it("запрет при уже включенной проверке: рядом сказано, что он значит", async () => {
    const api = show(demoPageWatch(true, { ...on, hold_new: false }));
    const button = await screen.findByRole("button", { name: /^Не выпускать статьи, пока/ });
    expect(screen.getByText(/статьи стоят и тогда, когда доля неизвестна.*переносятся на следующий месяц/)).toBeTruthy();
    fireEvent.click(button);
    await waitFor(() => expect(api.savePageWatch).toHaveBeenCalledWith({ hold_new: true }));
    await waitFor(() => expect(screen.queryByText(/статьи стоят и тогда, когда доля неизвестна/)).toBeNull());
  });

  it("запрет поставила сама проверка: сказано почему, владелец снимает, снятый назван снятым", async () => {
    const w = demoPageWatch(true, on);
    const released = demoPageWatch(true, { ...on, hold_new: false });
    const api = show({ ...w, gate: { ...w.gate, auto: "held", by: ["share"] } }, "owner", { savePageWatch: vi.fn(async () => ({ ...released, gate: { ...released.gate, auto: "released" } })) });
    expect(await screen.findByText(/Echo AI остановил выпуск сам/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Снять запрет новых статей" }));
    await waitFor(() => expect(api.savePageWatch).toHaveBeenCalledWith({ hold_new: false }));
    expect(await screen.findByText(/Запрет новых статей сняли вручную/)).toBeTruthy();
  });

  it("выпуск остановлен по последним статьям: названо это правило, доля страниц рядом только если держит и она", async () => {
    const w = demoPageWatch(true, on);
    const gate = { ...w.gate, auto: "held" as const, by: ["recent" as const], stuck: 7 };
    show({ ...w, gate });
    const line = await screen.findByText(/Google не взял больше половины из 10 последних статей.*сейчас не взято: 7/);
    expect(line.textContent).not.toContain("Нужно 60%");
    document.body.innerHTML = "";
    show({ ...w, gate: { ...gate, by: ["owner", "recent"], stuck: null } });
    const both = await screen.findByText(/Google не взял больше половины из 10 последних статей/);
    expect(both.textContent).toContain("Нужно 60%");
    expect(both.textContent).not.toContain("сейчас не взято");
    expect(both.textContent).not.toContain("чиним");
    document.body.innerHTML = "";
    show({ ...w, enabled: false, gate });
    expect((await screen.findByText(/Новые статьи не выходят: Google не взял больше половины/)).textContent).toContain("сам выпуск не возобновится");
    document.body.innerHTML = "";
    show({ ...w, enabled: false, starts_itself: true, gate });
    const soon = await screen.findByText(/Новые статьи не выходят: Google не взял больше половины/);
    expect(soon.textContent).toContain("когда включится, решим заново");
    expect(soon.textContent).not.toContain("не возобновится");
  });

  it("выпуск стоит из-за блога на поддомене: какие статьи не взяты и что с ними делать", async () => {
    const w = demoPageWatch(true, on);
    const a = (url: string, blog: boolean, over: object = {}) => ({ url, title: null, blog, reason: "not_crawled", ...over });
    const gate = { ...w.gate, auto: "held" as const, by: ["recent" as const], stuck: 2, place: "blog" as const, articles: [a("https://blog.example.ru/fasady/", true, { title: "Фасады кухни" }), a("https://blog.example.ru/petli/", true, { reason: "google_not_taken" })] };
    show({ ...w, gate });
    const box = (await screen.findByText(/Какие статьи Google не взял/)).closest("details")!;
    expect(box.textContent).toContain("(2)");
    expect(within(box).getByRole("link", { name: "Фасады кухни" }).getAttribute("href")).toBe("https://blog.example.ru/fasady/");
    expect(within(box).getByRole("link", { name: "/petli/" }).parentElement!.textContent).toContain("blog.example.ru: Google прочитал и не взял");
    expect(box.textContent).toContain("Помогут ссылки на них с сайта");
    document.body.innerHTML = "";
    show({ ...w, gate: { ...gate, place: "site", articles: [a("https://example.ru/blog/fasady/", false)] } });
    const own = (await screen.findByText(/Какие статьи Google не взял/)).closest("details")!;
    expect(own.textContent).not.toMatch(/поддомен|example\.ru/);
    document.body.innerHTML = "";
    show({ ...w, gate: { ...gate, articles: [] } });
    await screen.findByText(/Google не взял больше половины/);
    expect(screen.queryByText(/Какие статьи Google не взял/)).toBeNull();
  });

  it("карту сайта не прочитали ни разу: первую проверку не обещаем, она уже была", async () => {
    const w = { ...demoPageWatch(true, on), total: null, checked: null, indexed: null };
    show({ ...w, run: { at: "2026-12-31T00:40:00Z", status: "partial", error: "sitemap_not_found" } });
    expect(await screen.findByText("карту сайта пока не прочитали")).toBeTruthy();
    expect(screen.queryByText(/первая проверка/i)).toBeNull();
    document.body.innerHTML = "";
    show({ ...w, run: { at: null, status: null, error: null } });
    expect(await screen.findByText("первая проверка впереди")).toBeTruthy();
  });

  it("правило последних статей читается из ответа сервера, незнакомое не проходит", () => {
    const w = demoPageWatch(true, on);
    const read = (gate: object) => normalizePageWatch({ ...w, gate: { ...w.gate, ...gate } }).gate;
    expect(read({ by: ["recent", "x"], stuck: 6 })).toMatchObject({ by: ["recent"], stuck: 6 });
    expect(read({ by: undefined, stuck: undefined })).toMatchObject({ by: [], stuck: null });
    expect(read({ articles: undefined, place: "x" })).toMatchObject({ articles: [], place: null });
    const good = { url: "https://blog.example.ru/a/", title: null, blog: true, reason: "not_crawled" };
    expect(read({ articles: [good, { ...good, url: "javascript:alert(1)" }], place: "both" })).toMatchObject({ articles: [good], place: "both" });
  });

  it("Google ответил не обо всех адресах: проход не выглядит успешным", async () => {
    const w = demoPageWatch(true, on);
    show({ ...w, run: { ...w.run, status: "partial", error: "unanswered" } });
    expect(await screen.findByText(/на часть адресов Google не ответил/)).toBeTruthy();
  });

  it("решение убирает страницу из очереди и показывает визиты до и сейчас", async () => {
    const api = show(demoPageWatch(true, on));
    await screen.findAllByRole("button", { name: "В работу", hidden: true });
    const group = document.querySelector('[data-kind="merge"]') as HTMLElement;
    expect(within(group).getByText("/kak-vybrat-fasad/")).toBeTruthy();
    fireEvent.click(within(group).getByRole("button", { name: "В работу", hidden: true }));
    await waitFor(() => expect(api.decidePage).toHaveBeenCalledWith({ url: "https://example.ru/kak-vybrat-fasad-2/", kind: "merge", status: "in_work" }));
    await waitFor(() => expect(document.querySelector('[data-kind="merge"]')).toBeNull());
    expect(document.querySelector('[data-decided="/kak-vybrat-fasad-2/"]')?.textContent).toContain("В работе");
  });

  it("отказ сервера виден словами", async () => {
    show(demoPageWatch(true, on), "owner", { decidePage: vi.fn(async () => { throw new ApiRequestError("not_in_queue", 409); }) });
    await screen.findAllByRole("button", { name: "В работу", hidden: true });
    fireEvent.click(screen.getAllByRole("button", { name: "В работу", hidden: true })[0]);
    expect((await screen.findByRole("alert")).textContent).toContain("уже нет в списке");
  });

  it("ничего не проверено: нет данных, а не ноль и не «все в порядке»", async () => {
    const w = demoPageWatch(true, on);
    show({ ...w, indexed: null, checked: 0, groups: [], history: [], run: { ...w.run, error: "rate_limited" } });
    expect(await screen.findByText(/адресов в карте 120, проверенных пока нет/)).toBeTruthy();
    expect(document.querySelector(".an-tile .an-val")?.textContent).toBe("нет данных");
    expect(screen.queryByText(/что-то делать/)).toBeNull();
  });

  it("проверена часть: вывод только о проверенных", async () => {
    show({ ...demoPageWatch(true, on), indexed: 10, checked: 40, groups: [] });
    expect(await screen.findByText(/Среди проверенных страниц нет тех/)).toBeTruthy();
    expect(screen.getByText(/10 из 120 адресов карты, проверено 40/)).toBeTruthy();
  });

  it("карту ни разу не прочитали: о прежнем списке не говорим", async () => {
    const w = demoPageWatch(true, on);
    show({ ...w, total: null, checked: null, indexed: null, groups: [], history: [], run: { ...w.run, error: "sitemap_not_found" } });
    expect((await screen.findByText(/карта сайта не прочиталась/)).textContent).not.toContain("прежний");
  });

  it("включено, но доступ Google пропал: причина и ссылка видны", async () => {
    show({ ...demoPageWatch(true, on), not_ready: "action_required" });
    const note = await screen.findByText(/Google просит подключить доступ заново/);
    expect(within(note).getByRole("link").getAttribute("href")).toBe("/connect");
  });

  it("доля вниз, без округления до порога; нет данных это не ноль", () => {
    expect(sharePct({ indexed: 599, total: 1000 })).toBe(59);
    expect(sharePct({ indexed: null, total: 10 })).toBeNull();
    expect(sharePct({ indexed: 0, total: 0 })).toBeNull();
  });

  it("битый ответ: чужая схема адреса и неизвестный вид пропущены, запрет по умолчанию действует", () => {
    const row = { url: "https://a.ru/x", reason: "both", visits: null, target_url: "javascript:1" };
    const w = normalizePageWatch({ enabled: true, gate: {}, groups: [{ kind: "merge", count: 2, rows: [row, { url: "javascript:1" }] }, { kind: "drop", rows: [row] }] });
    expect(w.gate.blocked).toBe(true);
    expect(w.groups).toHaveLength(1);
    expect(w.groups[0].rows).toEqual([{ url: "https://a.ru/x", title: null, reason: "both", impressions: null, clicks: null, position: null, visits: null, target_url: null, trial: null }]);
    expect(() => normalizePageWatch({ enabled: true })).toThrow();
  });
});
