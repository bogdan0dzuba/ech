import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import type { Api, ArticleCard as Card } from "../../api/types";
import { SessionProvider } from "../../auth/session";
import ArticleCard from "./ArticleCard";
import { block, card, cardItem } from "./cardFixture";
import { reading } from "./readingFixture";

function show(c: Card | Error) {
  const getArticleCard = c instanceof Error ? vi.fn().mockRejectedValue(c) : vi.fn().mockResolvedValue(c);
  const getArticleReading = vi.fn().mockResolvedValue(reading({ status: "no_data", reason: "not_collected_yet", weeks: [] }));
  render(
    <ApiProvider api={{ getArticleCard, getArticleReading } as unknown as Api}>
      <MemoryRouter><ArticleCard articleId="a1" /></MemoryRouter>
    </ApiProvider>,
  );
  return getArticleCard;
}
/** Карточка внутри настоящего сеанса с этой ролью. */
function showAs(platform_role: string) {
  const api = { me: vi.fn().mockResolvedValue({ user: { id: "u" }, client: { id: "c" }, platform_role, membership_role: "owner", connections: [], admin_sections: [], site: null }), getArticleCard: vi.fn().mockResolvedValue(card()), getArticleReading: vi.fn().mockResolvedValue(reading({ status: "no_data", reason: "not_collected_yet", weeks: [] })) };
  render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><ArticleCard articleId="a1" /></MemoryRouter></SessionProvider></ApiProvider>);
}
const region = (name: string) => screen.getByRole("region", { name });

describe("карточка статьи", () => {
  it("«Что можно улучшить» и «После улучшений» видит команда, клиент нет", async () => {
    showAs("admin");
    expect(await screen.findByRole("region", { name: "Что можно улучшить" })).toBeTruthy();
    expect(region("После улучшений")).toBeTruthy();
    document.body.innerHTML = "";
    showAs("client");
    await screen.findByRole("region", { name: "Что менялось" });
    expect(screen.queryByRole("region", { name: "Что можно улучшить" })).toBeNull();
    expect(screen.queryByRole("region", { name: "После улучшений" })).toBeNull();
  });

  const closed = { status: "action_required", reason: "action_required" };
  it.each([
    { name: "Google не подключен", c: card({ results: { ...card().results, google: "not_connected", yandex: "action_required" }, periods: { ...card().periods, "28": { ...card().periods["28"], google: closed, metrika: closed } } as Card["periods"] }), said: /Подключите Google|не подключено|требует действия/ },
    { name: "статья новая", c: card({ results: { ...card().results, item: cardItem({ too_early: true, age_days: 3 }) } }), said: /Числа покажем через/ },
    { name: "период еще идет", c: card(), said: /ждем до/ },
  ])("сайт отключен, $name: без просьб и сроков (№1206, замечание 46)", async ({ c, said }) => {
    const open = async (site_off: { at: string } | null) => {
      const me = { user: { id: "u" }, client: { id: "c", site_off }, platform_role: "client", membership_role: "owner", connections: [], admin_sections: [], site: { site_url: "https://v.example" } };
      const api = { me: vi.fn().mockResolvedValue(me), getArticleCard: vi.fn().mockResolvedValue(c), getArticleReading: vi.fn().mockResolvedValue(reading({ status: "no_data", reason: "not_collected_yet", weeks: [] })) };
      const { unmount } = render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><ArticleCard articleId="a1" /></MemoryRouter></SessionProvider></ApiProvider>);
      await screen.findByRole("region", { name: "В поиске: показы и переходы" });
      await waitFor(() => expect(document.querySelector("[data-slot='reader-behavior']")).toBeTruthy());
      const out = { text: document.body.textContent!, links: document.querySelectorAll("a[href='/connect']").length };
      unmount();
      return out;
    };
    const works = await open(null);
    expect(works.text).toMatch(said);
    expect(works.text).toMatch(/ближайшего сбора/);
    const off = await open({ at: "2026-12-17T10:00:00Z" });
    expect(off.text).not.toMatch(said);
    expect(off.text).not.toMatch(/ближайшего сбора|не подключено|требует действия/);
    expect(off.links).toBe(0);
    expect(off.text).toMatch(/нет данных/i);
  });

  it.each([[null, true], [{ at: "2026-12-17T10:00:00Z" }, false]])("команда: будущие правки обещаем только у включенного сайта (отключен: %o)", async (site_off, promised) => {
    const c = card({ recommendation: { ...card().recommendation, action: null } });
    const me = { user: { id: "u" }, client: { id: "c", site_off }, platform_role: "admin", membership_role: "owner", connections: [], admin_sections: [], site: { site_url: "https://v.example" } };
    const api = { me: vi.fn().mockResolvedValue(me), getArticleCard: vi.fn().mockResolvedValue(c), getArticleReading: vi.fn().mockResolvedValue(reading({ status: "no_data", reason: "not_collected_yet", weeks: [] })) };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><ArticleCard articleId="a1" /></MemoryRouter></SessionProvider></ApiProvider>);
    const better = await screen.findByRole("region", { name: "Что можно улучшить" });
    expect(/продолжает работу сам/.test(better.textContent!)).toBe(promised);
    expect(/Когда мы улучшим/.test(region("После улучшений").textContent!)).toBe(promised);
    expect(region("После улучшений").textContent).toContain("Улучшений статьи после выхода пока не записано.");
  });

  it("сайт отключен, а рекомендация готова: чье решение, сказано по-прежнему", async () => {
    const me = { user: { id: "u" }, client: { id: "c", site_off: { at: "2026-12-17T10:00:00Z" } }, platform_role: "admin", membership_role: "owner", connections: [], admin_sections: [], site: { site_url: "https://v.example" } };
    const c = card({ recommendation: { ...card().recommendation, action: { code: "x", text: "Дополнить" } as never } });
    const api = { me: vi.fn().mockResolvedValue(me), getArticleCard: vi.fn().mockResolvedValue(c), getArticleReading: vi.fn().mockResolvedValue(reading({ status: "no_data", reason: "not_collected_yet", weeks: [] })) };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><ArticleCard articleId="a1" /></MemoryRouter></SessionProvider></ApiProvider>);
    expect((await screen.findByRole("region", { name: "Что можно улучшить" })).textContent).toMatch(/Решение о правке принимает редактор/);
  });

  it("шапка: дата выхода, площадка, возраст, ссылки на сайт и на текст", async () => {
    const get = show(card());
    await screen.findByRole("region", { name: "В поиске: показы и переходы" });
    expect(get).toHaveBeenCalledWith("a1");
    expect(screen.getByText(/Вышла 20\.11\.2026 · Сайт · 25 дней на сайте/)).toBeTruthy();
    expect((screen.getByRole("link", { name: "Открыть на сайте" }) as HTMLAnchorElement).href).toBe("https://v.example/raschet/");
    expect(screen.getByRole("link", { name: "Текст и решения" }).getAttribute("href")).toBe("/articles/a1");
  });

  it("поиск: индексация Яндекса и Google, числа за 7 дней, ожидание и «нет данных» словами, обновления поиска", async () => {
    show(card());
    const s = await screen.findByRole("region", { name: "В поиске: показы и переходы" });
    expect(s.textContent).toMatch(/Яндекс: в поиске, проверено 15\.12\.2026/);
    expect(s.textContent).toMatch(/Google: страница получала показы/);
    const row = (name: RegExp) => within(s).getByRole("row", { name });
    expect(row(/После выхода, 7 дней/).textContent).toMatch(/1\s200.*36.*9,4/);
    expect(row(/После выхода, 28 дней/).textContent).toContain("ждем до 21.12.2026");
    expect(row(/До выхода, 7 дней/).textContent).toContain("нет данных"); // страницы до выхода не было: не ноль
    expect(s.textContent).toMatch(/Числа из Google Search Console, получены 12\.12\.2026/);
    expect(s.textContent).toMatch(/Ноябрьское обновление основного алгоритма Google/);
    expect(within(s).getByRole("link", { name: "Справочник обновлений" })).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/показы 0\b| 0 показов/);
  });

  it("поиск, Яндекс: только отрезки после выхода и пояснение; до выхода строк нет", async () => {
    show(card());
    const s = await screen.findByRole("region", { name: "В поиске: показы и переходы" });
    await userEvent.click(within(s).getByRole("button", { name: "Яндекс" }));
    expect(within(s).getByRole("row", { name: /После выхода, 7 дней/ }).textContent).toMatch(/96.*4.*8,1/);
    expect(within(s).queryByRole("row", { name: /До выхода/ })).toBeNull();
    expect(s.textContent).toMatch(/До выхода Яндекс по адресу статьи данных не дает/);
    expect(s.textContent).toMatch(/Числа из Яндекс Вебмастера/);
  });

  it("поиск: Яндекс не собирается, а Google не подключен: причина вместо чисел и ссылка на подключение", async () => {
    const off = (from: string, to: string) => ({ status: "unavailable", from, to, impressions: null, clicks: null, ctr: null, position: null, fetched_at: null, source: "Google Search Console", reason: "not_connected" });
    show(card({ results: { google: "not_connected", yandex: "not_collected", min_age_days: 14, reason: null, item: cardItem({ indexing: { source: "Яндекс Вебмастер", state: null, checked_at: null }, windows: { before7: off("a", "b"), after7: off("a", "b"), before28: off("a", "b"), after28: off("a", "b") } as never }) } }));
    const s = await screen.findByRole("region", { name: "В поиске: показы и переходы" });
    expect(s.textContent).toMatch(/нет данных о странице в поиске/);
    expect(s.textContent).toMatch(/Google: не подключено\. Чисел по этой системе пока нет/);
    expect(within(s).getByRole("link", { name: "Подключите Google Search Console" }).getAttribute("href")).toBe("/connect");
  });

  it("рано судить и режим поддержки названы словами", async () => {
    const early = (from: string, to: string) => ({ status: "too_early", from, to, impressions: null, clicks: null, ctr: null, position: null, fetched_at: null, source: "Google Search Console" });
    show(card({ results: { google: "ok", yandex: "ok", min_age_days: 14, reason: null, item: cardItem({ too_early: true, age_days: 5, windows: { before7: early("a", "b"), after7: early("a", "b"), before28: early("a", "b"), after28: early("a", "b") } as never }) } }));
    const s = await screen.findByRole("region", { name: "В поиске: показы и переходы" });
    expect(s.textContent).toMatch(/Рано судить: с выхода прошло 5 дней\. Числа покажем через 14 дней после выхода, с 04\.12\.2026/);
    expect(within(s).queryByRole("table")).toBeNull(); // таблицы из слов «рано судить» нет: одна фраза
  });

  it("за период: визиты, цели, клики и показы с источником и датами; цели не выбраны это не ноль", async () => {
    show(card());
    const s = await screen.findByRole("region", { name: "Визиты, цели и клики за период" });
    const tile = (m: string) => s.querySelector(`[data-metric="${m}"]`)!.textContent!;
    expect(tile("visits")).toContain("22");
    expect(tile("visits")).toContain("Яндекс Метрика");
    expect(tile("visits")).toContain("10% от визитов из поиска сайта");
    expect(tile("leads")).toContain("нет данных");
    expect(tile("leads")).toContain("цели-заявки не выбраны");
    expect(tile("google-clicks")).toContain("31");
    expect(tile("google-impressions")).toContain("640");
    expect(s.textContent).toMatch(/17\.11\.2026 – 14\.12\.2026/);
    await userEvent.click(within(s).getByRole("button", { name: "90 дней" }));
    expect(tile("visits")).toContain("нет данных");
    expect(tile("visits")).toContain("статья вышла позже этого периода");
    await userEvent.click(within(s).getByRole("button", { name: "с начала работы" }));
    expect(tile("google-clicks")).toContain("дата начала работы не определена");
  });

  it("заявок нет данных: подпись нейтральная, не «цели сменились»", async () => {
    const p = card().periods["28"]!;
    show(card({ periods: { ...card().periods, "28": { ...p, metrika: block("Яндекс Метрика", { visits: 22, leads: null }, { leads_reason: "no_data" }) } } }));
    const s = await screen.findByRole("region", { name: "Визиты, цели и клики за период" });
    expect(s.querySelector('[data-metric="leads"]')!.textContent).toContain("заявок нет данных");
    expect(s.textContent).not.toContain("цели сменились");
  });

  it("история, рекомендации, улучшения и место для читателей без выдуманных чисел", async () => {
    show(card());
    await screen.findByRole("region", { name: "Что менялось" });
    expect(region("Что менялось").textContent).toMatch(/20\.11\.2026.*Вышла: Сайт/);
    expect(region("Что менялось").textContent).toMatch(/Статья утверждена/);
    const r = region("Что можно улучшить");
    expect(r.textContent).toContain("Наблюдение продолжается");
    expect(r.textContent).toContain("Статья младше 28 дней: рано судить");
    expect(r.textContent).toContain("Echo AI продолжает работу сам, от вас ничего не требуется");
    expect(region("После улучшений").textContent).toContain("Улучшений статьи после выхода пока не записано");
    const reader = await vi.waitFor(() => {
      const found = document.querySelector('[data-slot="reader-behavior"]');
      if (!found) throw new Error("ждем блок");
      return found.textContent;
    });
    expect(reader).toContain("Чтение статьи еще не собрано");
    expect(document.body.textContent).not.toMatch(/правок не было/);
  });

  it("совет без отдельной причины называет, что видно по числам", async () => {
    show(card({ recommendation: { inputs: "numbers", rules_version: 2, status: "recommendation", status_text: "Одна правка", situation_text: "Яндекс показывает статью, но ее почти не открывают", reason: null, action: { code: "retitle", text: "Уточнить заголовок" }, competing: null, limitations: [] } }));
    const r = await screen.findByRole("region", { name: "Что можно улучшить" });
    expect(r.textContent).toContain("Яндекс показывает статью, но ее почти не открывают.");
  });

  it("рекомендация с действием: правка, конкурирующее объяснение и ограничения", async () => {
    show(card({ recommendation: { inputs: "numbers", rules_version: 1, status: "recommendation", status_text: "Одна правка", reason: { code: "x", text: "доля кликов снижается" }, action: { code: "retitle", text: "Уточнить заголовок" }, competing: { code: "ctr_drop", text: "Мог измениться состав запросов" }, limitations: [{ code: "no_segments", text: "разбивки по устройствам нет" }] } }));
    const r = await screen.findByRole("region", { name: "Что можно улучшить" });
    expect(r.textContent).toContain("Что сделать: Уточнить заголовок");
    expect(r.textContent).toContain("Что еще могло повлиять: Мог измениться состав запросов");
    expect(r.textContent).toContain("Ограничение: разбивки по устройствам нет");
    expect(r.textContent).toContain("сама статья не меняется"); // предложение не выдается за сделанную правку
    expect(r.textContent).not.toContain("правку предложим");
  });

  it("не вышла, снята и вне сбора: числовых блоков нет, причина названа", async () => {
    show(card({ published: [], published_on: null, age_days: null, url: null, periods: {}, results: { google: "ok", yandex: "ok", min_age_days: 14, reason: "not_published", item: null } }));
    await screen.findByRole("region", { name: "Что менялось" });
    expect(screen.getByText("Еще не вышла")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "В поиске: показы и переходы" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Визиты, цели и клики за период" })).toBeNull();
  });

  it("вне сбора Search Console и снятая: объяснение, а не нули", async () => {
    show(card({ results: { google: "ok", yandex: "ok", min_age_days: 14, reason: "not_in_collection", item: null }, periods: {} }));
    expect(await screen.findByText(/пока не включили в сбор чисел поиска/)).toBeTruthy();
  });

  it("история длиннее пяти записей сворачивается", async () => {
    const many = Array.from({ length: 7 }, (_, i) => ({ at: `2026-11-${10 + i}T09:00:00Z`, kind: "article_content_changed", by: "echo" as const, text: `Правка ${i}` }));
    show(card({ history: many }));
    const h = await screen.findByRole("region", { name: "Что менялось" });
    expect(within(h).getAllByRole("listitem")).toHaveLength(5);
    await userEvent.click(within(h).getByRole("button", { name: /Показать все \(7\)/ }));
    expect(within(h).getAllByRole("listitem")).toHaveLength(7);
  });

  it("сбой загрузки: понятная ошибка и повтор", async () => {
    show(new Error("boom"));
    expect(await screen.findByText("Не удалось загрузить подробности")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Повторить" })).toBeTruthy();
  });
});

describe("данные блока", () => {
  it("блок без числа не показывает ноль", () => {
    expect(block("x", { visits: null }).values.visits).toBeNull();
  });
});
