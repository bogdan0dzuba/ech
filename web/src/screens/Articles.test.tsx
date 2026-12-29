import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { Api, ArticleSummary, Me } from "../api/types";
import { SessionProvider } from "../auth/session";
import { ApproveAll } from "./articles/ApproveAll";
import { card } from "./articles/cardFixture";
import { ToastHost } from "../ui/kit";
import Articles from "./Articles";
import Published from "./Published";
import { ArticlesSection } from "./Sections";

vi.mock("./BlogConnect", () => ({ BlogStatusLine: ({ covered }: { covered?: boolean }) => (covered ? null : <p>Подключить блог</p>) }));

const a = (id: string, status: ArticleSummary["status"], title: string): ArticleSummary => ({ id, slug: id, title, status, publish_at: "2026-11-20T09:00:00Z", updated_at: "2026-11-20T09:00:00Z" });

function show(items: ArticleSummary[], path = "/articles") {
  const api = {
    getAutoAccept: vi.fn().mockResolvedValue({ enabled: false }), listArticles: vi.fn().mockResolvedValue(items),
    getArticleCard: vi.fn().mockResolvedValue(card()),
    listPublished: vi.fn().mockResolvedValue({ site_host: "example.test", items: items.filter((x) => x.status === "published").map((x) => ({
      article_id: x.id, title: x.title, channel: "site", published_at: x.publish_at, url: "https://example.test/a/", host: "example.test", withdrawn: false,
    })) }),
    listPublishedResults: vi.fn().mockResolvedValue({ google: "ok", min_age_days: 14, items: [] }),
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route element={<ArticlesSection />}>
            <Route path="/articles" element={<Articles />} />
            <Route path="/published" element={<Published />} />
            <Route path="/strategy" element={<h1>План месяца</h1>} />
          </Route>
        </Routes>
      </MemoryRouter>
    </ApiProvider>,
  );
  return api;
}

describe("список статей", () => {
  it("все статьи вышли: вкладка «До публикации» не обещает первую статью", async () => {
    show([a("x", "published", "Вышла")]);
    expect(await screen.findByText("Статей до публикации пока нет")).toBeTruthy();
    expect(screen.getByText(/Вышедшие смотрите во вкладке «Опубликованы»/)).toBeTruthy();
    expect(screen.queryByText(/первая статья/)).toBeNull();
  });

  it("прежняя ссылка на «Черновики» открывает «До публикации» со всеми статусами", async () => {
    show([
      a("d", "draft", "Первый материал"),
      a("r", "in_review", "Второй материал"),
      a("v", "revision_requested", "Третий материал"),
      a("p", "approved", "Утвержденная"),
      a("s", "scheduled", "По расписанию"),
      a("x", "published", "Вышла"),
    ], "/articles?section=drafts");
    expect(await screen.findByText("Второй материал")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "До публикации" }).getAttribute("aria-selected")).toBe("true");
    await userEvent.click(within(await screen.findByRole("group", { name: "Статус статьи" })).getByRole("button", { name: /^Все/ }));
    for (const title of ["Первый материал", "Второй материал", "Третий материал", "Утвержденная", "По расписанию"]) expect(screen.getByText(title)).toBeTruthy();
    expect(screen.queryByText("Вышла")).toBeNull();
    expect(screen.getByText("Первый материал").closest("a")?.getAttribute("href")).toBe("/articles/d");
  });
  it.each([
    { membership_role: "owner" as const },
    { membership_role: "member" as const },
    { membership_role: "member" as const, support: { expires_at: "2026-12-18T20:00:00Z" } },
  ])("подпись согласования учитывает роль $membership_role", async (role) => {
    const me: Me = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "p", name: "Сайт", slug: "site" }, platform_role: "client",
      admin_sections: [], connections: [], site: null, ...role,
    };
    const api = { me: vi.fn().mockResolvedValue(me), getAutoAccept: vi.fn().mockResolvedValue({ enabled: false }), listArticles: vi.fn().mockResolvedValue([a("a", "in_review", "Статья")]) };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Articles /></MemoryRouter></SessionProvider></ApiProvider>);
    expect(await screen.findByText("Статья")).toBeTruthy();
    if (role.membership_role === "owner") {
      expect(await screen.findByText(/вашего решения\./)).toBeTruthy();
      expect(screen.getByText("Ждет вашего решения")).toBeTruthy();
      expect(screen.queryByText("Тексты, подписи и картинки меняет владелец проекта.")).toBeNull();
    } else {
      expect(screen.getByText("Тексты, подписи и картинки меняет владелец проекта.")).toBeTruthy();
      expect(await screen.findByText(/на согласовании у владельца проекта/)).toBeTruthy();
      expect(document.body.textContent).not.toMatch(/вашего решения|Ваше решение/i);
      expect(screen.getByText("На согласовании", { selector: ".badge" })).toBeTruthy();
    }
  });
  it("набранный поиск на месте после перехода на соседнюю вкладку и обратно", async () => {
    show([a("a", "in_review", "Обычная статья"), a("c", "in_review", "Вторая статья"), a("b", "published", "Вышедшая статья"), a("d", "published", "Еще вышедшая")]);
    await userEvent.type(await screen.findByLabelText("Найти статью по названию"), "обычн");
    await userEvent.click(screen.getByRole("tab", { name: "Опубликованы" }));
    expect((await screen.findByLabelText<HTMLInputElement>("Найти статью по названию")).value).toBe("");
    await userEvent.click(screen.getByRole("tab", { name: "До публикации" }));
    expect((await screen.findByLabelText<HTMLInputElement>("Найти статью по названию")).value).toBe("обычн");
  });
  it.each(["owner", "member"] as const)("автоматическое принятие, роль %s: решение не просим, владелец может взять его на себя", async (role) => {
    const me: Me = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "p", name: "Сайт", slug: "site" }, platform_role: "client",
      admin_sections: [], connections: [], site: null, membership_role: role,
    };
    const getAutoAccept = vi.fn().mockResolvedValueOnce({ enabled: true }).mockResolvedValue({ enabled: false });
    const setAutoAccept = vi.fn().mockResolvedValue({ enabled: false });
    const api = { me: vi.fn().mockResolvedValue(me), getAutoAccept, setAutoAccept, listArticles: vi.fn().mockResolvedValueOnce([{ ...a("a", "in_review", "Статья"), auto_accept: true }]).mockResolvedValue([a("a", "in_review", "Статья")]) };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Articles /></MemoryRouter></SessionProvider></ApiProvider>);
    expect(await screen.findByText(/Статьи выходят на сайт сами/)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/Решение не нужно|Ждет вашего решения/); // вступление уже сказало
    expect(screen.queryByText(/Без вашего согласия/)).toBeNull();
    if (role === "member") {
      expect(screen.queryByRole("button", { name: "Согласовывать статьи самому" })).toBeNull();
      return;
    }
    await userEvent.click(await screen.findByRole("button", { name: "Согласовывать статьи самому" }));
    expect(setAutoAccept).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, согласовывать самому" }));
    expect(await screen.findByText("Ждет вашего решения")).toBeTruthy();
    expect(setAutoAccept).toHaveBeenCalledWith(false);
    expect(screen.queryByText(/Статьи выходят на сайт сами/)).toBeNull();
  });
  it.each(["owner", "member"] as const)("режим выключен до переезда сайта, роль %s: статьи согласует клиент, владелец включает автоматический выход", async (role) => {
    const me: Me = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "p", name: "Сайт", slug: "site" }, platform_role: "client",
      admin_sections: [], connections: [], site: null, membership_role: role,
    };
    const getAutoAccept = vi.fn().mockResolvedValueOnce({ enabled: false, turned_off: false, can_enable: true }).mockResolvedValue({ enabled: true, turned_off: false, can_enable: false });
    const setAutoAccept = vi.fn().mockRejectedValueOnce(new ApiRequestError("auto_accept_unavailable", 409)).mockResolvedValue({ enabled: true });
    const api = { me: vi.fn().mockResolvedValue(me), getAutoAccept, setAutoAccept, listArticles: vi.fn().mockResolvedValueOnce([a("a", "in_review", "Статья")]).mockResolvedValue([{ ...a("a", "in_review", "Статья"), auto_accept: true }]) };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Articles /></MemoryRouter></SessionProvider></ApiProvider>);
    if (role === "member") {
      expect(await screen.findByText(/на согласовании у владельца проекта/)).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Включить автоматический выход" })).toBeNull();
      return;
    }
    expect(await screen.findByText(/Без вашего согласия ничего не публикуется/)).toBeTruthy();
    await userEvent.click(await screen.findByRole("button", { name: "Включить автоматический выход" }));
    expect(screen.getByText(/Сами начнут выходить и готовые статьи/)).toBeTruthy();
    expect(setAutoAccept).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, включить" }));
    expect(await screen.findByText(/Сейчас это недоступно/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Да, включить" }));
    expect(await screen.findByText(/Статьи выходят на сайт сами/)).toBeTruthy();
    expect(screen.queryByText("Ждет вашего решения")).toBeNull();
    expect(setAutoAccept).toHaveBeenLastCalledWith(true);
    expect(await screen.findByRole("button", { name: "Согласовывать статьи самому" })).toBeTruthy();
  });
  it.each([
    ["held", /Работа по сайту остановлена/, "Готова, ждет выпуска"],
    ["index", /Новые статьи пока не выходят: Google взял/, "Готова, выпуск приостановлен"],
    ["publisher", /остановлен на нашей стороне/, "Готова, ждет выпуска"],
    ["merge", /каждая приходит запросом в GitHub/, "Придет запросом в GitHub: 20.11.2026"],
    ["place", /Подключить блог/, "Готова, ждет выпуска"],
  ] as const)("выпуск держит %s: одно сообщение и ни одной обещанной даты", async (stopped, text, row) => {
    const me: Me = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "p", name: "Сайт", slug: "site" }, platform_role: "client",
      admin_sections: [], connections: [], site: null, membership_role: "owner",
    };
    const api = { me: vi.fn().mockResolvedValue(me), getAutoAccept: vi.fn().mockResolvedValue({ enabled: true, stopped }), listArticles: vi.fn().mockResolvedValue([{ ...a("a", "in_review", "Статья"), auto_accept: true, stopped }]) };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Articles /></MemoryRouter></SessionProvider></ApiProvider>);
    expect(await screen.findByText(text)).toBeTruthy();
    expect(screen.getByText(row)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/выходят на сайт сами|Выйдет/);
    if (stopped !== "place") expect(screen.queryByText("Подключить блог")).toBeNull();
    // запрет бывает и при выключенной проверке: сам он тогда не снимется, поэтому ведем туда, где причина и кнопка
    expect(document.body.textContent).not.toMatch(stopped === "index" ? /ничего не нужно|ждем/i : /^$/);
    const more = screen.queryByRole("link", { name: "Подробнее" })?.getAttribute("href") ?? null;
    expect(more).toBe(({ index: "/analytics?tab=pages", merge: "/connect?step=access" } as Record<string, string>)[stopped] ?? null);
  });
  it("запрет из-за Google: причина, день проверки и что дальше", async () => {
    const me: Me = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "p", name: "Сайт", slug: "site" }, platform_role: "client",
      admin_sections: [], connections: [], site: null, membership_role: "owner",
    };
    const stop = { stopped: "index", stopped_index: { why: "share", checking: true, needs_google: false, starts_itself: false, next_check: "2026-12-30", then_merge: true } };
    const api = { me: vi.fn().mockResolvedValue(me), getAutoAccept: vi.fn().mockResolvedValue({ enabled: true, ...stop }), listArticles: vi.fn().mockResolvedValue([{ ...a("a", "approved", "Статья"), stopped: "index" }]) };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Articles /></MemoryRouter></SessionProvider></ApiProvider>);
    expect(await screen.findByText("Выпуск новых статей приостановлен: по нашим проверкам Google взял в поиск мало страниц сайта. Проверяем раз в день, следующая проверка 30.12.2026. Ограничение действует, пока Google не возьмет больше страниц. Потом каждую статью еще нужно будет принять в GitHub.")).toBeTruthy();
    expect(screen.getByText("Готова, выпуск приостановлен")).toBeTruthy();
  });
  it("«Согласовать все»: после вопроса, по версии каждой статьи, чувствительные и сбои не прячем", async () => {
    const me: Me = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "p", name: "Сайт", slug: "site" }, platform_role: "client",
      admin_sections: [], connections: [], site: null, membership_role: "owner",
    };
    const list = [a("ok", "in_review", "Обычная"), a("med", "in_review", "О лечении"), a("bad", "in_review", "Сменился текст"), a("gone", "in_review", "Решена рядом"), a("old", "in_review", "Старая"), a("d", "draft", "Черновик")];
    const getArticle = vi.fn(async (id: string) => ({ ...list.find((x) => x.id === id)!, status: id === "gone" ? "approved" : "in_review", content_sha256: `sha-${id}`, sensitive: id === "med", topic_unmarked: id === "old" }));
    const decideArticle = vi.fn(async (id: string) => { if (id === "bad") throw new ApiRequestError("stale_version", 409); return {}; });
    // задержка важна: пока список грузится, кнопка снимается с экрана, а сообщение о сбое должно остаться
    const listArticles = vi.fn().mockResolvedValueOnce(list).mockImplementation(() => new Promise((ok) => setTimeout(() => ok(list.map((x) => (["ok", "gone", "old"].includes(x.id) ? { ...x, status: "approved" } : x))), 50)));
    const api = { me: vi.fn().mockResolvedValue(me), getAutoAccept: vi.fn().mockResolvedValue({ enabled: false }), listArticles, getArticle, decideArticle };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Articles /></MemoryRouter></SessionProvider></ApiProvider>);
    await userEvent.click(await screen.findByRole("button", { name: "Согласовать все (5)" }));
    expect(await screen.findByText(/Вы согласуете 3 статьи, не открывая/)).toBeTruthy();
    expect(screen.queryByText(/нет в списке/)).toBeNull();
    await userEvent.type(screen.getByLabelText("Найти статью по названию"), "обычн");
    expect(screen.getByText(/Вы согласуете 3 статьи/).textContent).toContain("Сюда входят и статьи, которых сейчас нет в списке"); // поиск скрыл часть, а согласие на все
    await userEvent.clear(screen.getByLabelText("Найти статью по названию"));
    expect(screen.queryByText(/нет в списке/)).toBeNull();
    expect(screen.getByText(/Тема не отмечена/).textContent).toMatch(/: Старая\.$/);
    expect(screen.getByText(/откройте и согласуйте отдельно/).textContent).toMatch(/: О лечении\.$/);
    expect(decideArticle).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Да, согласовать" }));
    expect(await screen.findByRole("button", { name: "Согласовать все (2)" })).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toBe("Согласовано 2 из 3. «Сменился текст»: текст изменился, прочитайте новую версию.");
    expect(decideArticle.mock.calls).toEqual(["ok", "bad", "old"].map((id) => [id, { decision: "approve", content_sha256: `sha-${id}` }]));
  });
  it.each([
    [new ApiRequestError("work_unavailable", 409), 1, /согласование сейчас недоступно/],
    [new ApiRequestError("network", 0), 2, /ответа нет, проверьте статус в списке/],
    [new ApiRequestError("not_decidable", 409), 2, /решения уже не ждет/],
    [new ApiRequestError("server_error", 500), 2, /ответа нет, проверьте статус в списке/],
    [new ApiRequestError("not_authenticated", 401), 1, /[^.]\.$/],
    [new ApiRequestError("forbidden", 403), 1, /[^.]\.$/],
  ])("«Согласовать все»: %s", async (error, calls, text) => {
    const list = [a("one", "in_review", "Первая"), a("two", "in_review", "Вторая")];
    const decideArticle = vi.fn().mockRejectedValue(error), onDone = vi.fn();
    const api = { getArticle: vi.fn(async (id: string) => ({ ...list.find((x) => x.id === id)!, content_sha256: "s" })), decideArticle };
    render(<ApiProvider api={api as unknown as Api}><MemoryRouter><ApproveAll items={list} onDone={onDone} /></MemoryRouter></ApiProvider>);
    await userEvent.click(screen.getByRole("button", { name: "Согласовать все (2)" }));
    await userEvent.click(await screen.findByRole("button", { name: "Да, согласовать" }));
    await vi.waitFor(() => expect(onDone).toHaveBeenCalledWith(expect.stringMatching(text)));
    expect(decideArticle).toHaveBeenCalledTimes(calls);
  });
  it.each([false, true])("«Согласовать все»: сайт сменили посреди работы, остальные статьи не трогаем (ответ пришел уже другому сайту: %s)", async (elsewhere) => {
    const list = [a("one", "in_review", "Первая"), a("two", "in_review", "Вторая")];
    let release: () => void = () => {};
    const decideArticle = vi.fn(() => new Promise<void>((ok, no) => { release = () => (elsewhere ? no(new ApiRequestError("project_changed_done", 409)) : ok()); })), onDone = vi.fn();
    const api = { getArticle: vi.fn(async (id: string) => ({ ...list.find((x) => x.id === id)!, content_sha256: "s" })), decideArticle };
    const { unmount } = render(<ApiProvider api={api as unknown as Api}><MemoryRouter><ApproveAll items={list} onDone={onDone} /></MemoryRouter></ApiProvider>);
    const host = render(<ToastHost />);
    await userEvent.click(screen.getByRole("button", { name: "Согласовать все (2)" }));
    await userEvent.click(await screen.findByRole("button", { name: "Да, согласовать" }));
    unmount();
    release();
    expect(await screen.findByText("Согласовано 1 из 2, остальные проверьте в «Статьях»")).toBeTruthy();
    expect(decideArticle).toHaveBeenCalledTimes(1);
    expect(onDone).not.toHaveBeenCalled();
    host.unmount();
  });
  it("«Согласовать все»: ушли на последней статье, и она не согласовалась: об этом сказано", async () => {
    const one = a("one", "in_review", "Первая");
    let fail: () => void = () => {};
    const decideArticle = vi.fn(() => new Promise<void>((_, no) => { fail = () => no(new ApiRequestError("stale_version", 409)); })), onDone = vi.fn();
    const api = { getArticle: vi.fn().mockResolvedValue({ ...one, content_sha256: "s" }), decideArticle };
    const { unmount } = render(<ApiProvider api={api as unknown as Api}><MemoryRouter><ApproveAll items={[one]} onDone={onDone} /></MemoryRouter></ApiProvider>);
    const host = render(<ToastHost />);
    await userEvent.click(screen.getByRole("button", { name: "Согласовать все (1)" }));
    await userEvent.click(await screen.findByRole("button", { name: "Да, согласовать" }));
    expect(screen.getByText(/Не закрывайте «Статьи»/)).toBeTruthy();
    unmount();
    fail();
    expect(await screen.findByText("Согласовано 0 из 1, остальные проверьте в «Статьях»")).toBeTruthy();
    expect(onDone).not.toHaveBeenCalled();
    host.unmount();
  });
  it("«Согласовать все»: ушли на последней статье, и она согласовалась: сказано «Согласовано», проверять нечего", async () => {
    const one = a("one", "in_review", "Первая");
    let release: () => void = () => {};
    const decideArticle = vi.fn(() => new Promise<void>((ok) => { release = ok; }));
    const api = { getArticle: vi.fn().mockResolvedValue({ ...one, content_sha256: "s" }), decideArticle };
    const { unmount } = render(<ApiProvider api={api as unknown as Api}><MemoryRouter><ApproveAll items={[one]} onDone={vi.fn()} /></MemoryRouter></ApiProvider>);
    const host = render(<ToastHost />);
    await userEvent.click(screen.getByRole("button", { name: "Согласовать все (1)" }));
    await userEvent.click(await screen.findByRole("button", { name: "Да, согласовать" }));
    unmount();
    release();
    expect(await screen.findByText("Согласовано: 1 статья")).toBeTruthy();
    expect(screen.queryByText(/остальные проверьте/)).toBeNull();
    host.unmount();
  });
  it("«Согласовать все»: статью с новым вариантом текста не трогаем и называем", async () => {
    const list = [a("one", "in_review", "Первая"), a("two", "in_review", "Вторая")];
    const decideArticle = vi.fn().mockResolvedValue({}), onDone = vi.fn();
    const api = { getArticle: vi.fn(async (id: string) => ({ ...list.find((x) => x.id === id)!, content_sha256: "s", site_draft: id === "two" ? { offer: { title: "Прежняя", blocks: [] } } : null })), decideArticle };
    render(<ApiProvider api={api as unknown as Api}><MemoryRouter><ApproveAll items={list} onDone={onDone} /></MemoryRouter></ApiProvider>);
    await userEvent.click(screen.getByRole("button", { name: "Согласовать все (2)" }));
    expect((await screen.findByText(/выберите, какой оставить/)).textContent).toMatch(/: Вторая\.$/);
    await userEvent.click(screen.getByRole("button", { name: "Да, согласовать" }));
    await vi.waitFor(() => expect(onDone).toHaveBeenCalledWith(null));
    expect(decideArticle.mock.calls.map((c) => c[0])).toEqual(["one"]);
  });
  it("«Согласовать все»: статьи уже решены в другом окне, список обновляется", async () => {
    const onDone = vi.fn(), one = a("one", "in_review", "Первая");
    const api = { getArticle: vi.fn().mockResolvedValue({ ...one, status: "approved" }) };
    render(<ApiProvider api={api as unknown as Api}><MemoryRouter><ApproveAll items={[one]} onDone={onDone} /></MemoryRouter></ApiProvider>);
    await userEvent.click(screen.getByRole("button", { name: "Согласовать все (1)" }));
    expect(await screen.findByText("Статьи уже не ждут решения.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Да, согласовать" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Закрыть" }));
    expect(onDone).toHaveBeenCalledWith(null);
  });
  it.each([[true, 1], [false, 0]])("обещаем «без вашего согласия» только при явном отказе от автоматического выхода: %s", async (turned_off, n) => {
    const me: Me = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "p", name: "Сайт", slug: "site" }, platform_role: "client",
      admin_sections: [], connections: [], site: null, membership_role: "owner",
    };
    const api = { me: vi.fn().mockResolvedValue(me), getAutoAccept: vi.fn().mockResolvedValue({ enabled: false, turned_off }), listArticles: vi.fn().mockResolvedValue([a("a", "in_review", "Статья")]) };
    render(<ApiProvider api={api as unknown as Api}><SessionProvider><MemoryRouter><Articles /></MemoryRouter></SessionProvider></ApiProvider>);
    expect(await screen.findByText(/1 статья ждет вашего решения/)).toBeTruthy();
    expect(screen.queryAllByText(/Без вашего согласия ничего не публикуется/)).toHaveLength(n);
  });
  it("карточка результатов только у опубликованной статьи, загружается по запросу", async () => {
    const { getArticleCard, listPublished } = show([a("a1", "published", "Вышла"), a("a2", "in_review", "Ждет решения статья")]);
    await screen.findByText("Ждет решения статья");
    expect(screen.queryByRole("group", { name: "Статус статьи" })).toBeNull(); // один вид статей: выбирать не из чего
    expect(screen.queryByText("Вышла")).toBeNull();
    expect(listPublished).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("tab", { name: "Опубликованы" }));
    const open = await screen.findByRole("button", { name: /Подробнее про статью «Вышла»/ });
    expect(getArticleCard).not.toHaveBeenCalled();
    await userEvent.click(open);
    expect(await screen.findByRole("region", { name: "В поиске: показы и переходы" })).toBeTruthy();
    expect(getArticleCard).toHaveBeenCalledWith("a1");
    await userEvent.click(screen.getByRole("button", { name: /Свернуть про статью/ }));
    expect(screen.queryByRole("region", { name: "В поиске: показы и переходы" })).toBeNull();
  });

  it("один ряд вкладок и фильтр со счетчиками без опубликованных, доступны отклоненные статьи", async () => {
    show([a("a1", "published", "Вышла"), a("a2", "in_review", "Ждет решения статья"), a("a3", "rejected", "Отклоненная")]);
    expect(await screen.findByRole("button", { name: "Ждут решения 1" })).toBeTruthy();
    expect(screen.getAllByRole("tablist")).toHaveLength(1);
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["До публикации", "Опубликованы"]);
    expect(screen.getByRole("button", { name: "Все 2" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Вышедшие|Опубликованы/ })).toBeNull();
    await userEvent.click(within(await screen.findByRole("group", { name: "Статус статьи" })).getByRole("button", { name: /^Сняты/ }));
    expect(screen.getByText("Отклоненная")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Подготовка/ })).toBeNull(); // пустой отбор не показываем
    await userEvent.type(screen.getByLabelText("Найти статью по названию"), "откл");
    expect(screen.getByRole("button", { name: "Все 1" })).toBeTruthy(); // число на кнопке считает найденное
  });

  it("поиск и порядок: статья без даты всегда в конце", async () => {
    show([
      { ...a("n", "draft", "Без даты"), publish_at: null },
      { ...a("l", "approved", "Бюджет на рекламу"), publish_at: "2027-01-10T09:00:00Z" },
      { ...a("s", "approved", "Аудит сайта"), publish_at: "2027-01-02T09:00:00Z" },
    ]);
    await screen.findByText("Без даты");
    const titles = () => [...document.querySelectorAll(".arow-title")].map((e) => e.textContent);
    expect(titles()).toEqual(["Без даты", "Бюджет на рекламу", "Аудит сайта"]);
    await userEvent.selectOptions(screen.getByLabelText("Порядок"), "date");
    expect(titles()).toEqual(["Аудит сайта", "Бюджет на рекламу", "Без даты"]);
    await userEvent.selectOptions(screen.getByLabelText("Порядок"), "title");
    expect(titles()).toEqual(["Аудит сайта", "Без даты", "Бюджет на рекламу"]);
    await userEvent.type(screen.getByLabelText("Найти статью по названию"), " АУДИТ ");
    expect(titles()).toEqual(["Аудит сайта"]);
    await userEvent.type(screen.getByLabelText("Найти статью по названию"), "ъъ");
    expect(screen.getByText("Такой статьи нет")).toBeTruthy();
  });


  it("ближайший выход: снятая и отклоненная после тех, что выйдут", async () => {
    show([{ ...a("w", "withdrawn", "Снятая"), publish_at: "2026-10-01T09:00:00Z" }, { ...a("s", "scheduled", "Выйдет"), publish_at: "2027-01-02T09:00:00Z" }]);
    await userEvent.selectOptions(await screen.findByLabelText("Порядок"), "date");
    expect([...document.querySelectorAll(".arow-title")].map((e) => e.textContent)).toEqual(["Выйдет", "Снятая"]);
  });

  it("вкладка публикаций открывает список, возвращение сохраняет согласование", async () => {
    show([a("a2", "in_review", "Ждет решения статья")]);
    await userEvent.click(await screen.findByRole("tab", { name: "Опубликованы" }));
    expect(await screen.findByText("Пока ничего не вышло")).toBeTruthy();
    await userEvent.click(screen.getByRole("tab", { name: "До публикации" }));
    expect(await screen.findByText("Ждет решения статья")).toBeTruthy();
  });

  it.each(["/articles?section=published", "/published"])("ссылка %s открывает опубликованные без запроса рабочих статей", async (path) => {
    const { listArticles } = show([], path);
    expect(await screen.findByText("Пока ничего не вышло")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Опубликованы" }).getAttribute("aria-selected")).toBe("true");
    expect(listArticles).not.toHaveBeenCalled();
  });

  it("из плана можно вернуться к работе, подготовка не скрыта при пустом согласовании", async () => {
    show([a("a3", "draft", "Черновик статьи")]);
    await userEvent.click(await screen.findByRole("link", { name: "План месяца" }));
    await userEvent.click(screen.getByRole("link", { name: "К статьям" }));
    expect(await screen.findByText("Черновик статьи")).toBeTruthy();
  });

  it.each(["scheduled", "paused", "setup", "awaiting_payment", "completed"] as const)("при состоянии %s сохраняет статьи, но не призывает принимать новые", async (promotion) => {
    const item = a("a2", "in_review", "Ждет решения статья");
    const me: Me = {
      user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
      client: { id: "p", name: "Сайт", slug: "site" }, platform_role: "client", membership_role: "owner",
      admin_sections: [], connections: [], site: null,
      projects: [{ id: "p", name: "Сайт", slug: "site", current: true, role: "owner", site_url: null, promotion }],
    };
    const api = { me: vi.fn().mockResolvedValue(me), getAutoAccept: vi.fn().mockResolvedValue({ enabled: false }), listArticles: vi.fn().mockResolvedValue([
      item, a("a3", "scheduled", "Плановая"), { ...a("a4", "approved", "Раздел сайта"), publish_target: { ready: false, reason: "manual_section" } },
    ]) };
    render(
      <ApiProvider api={api as unknown as Api}>
        <SessionProvider><MemoryRouter><Articles /></MemoryRouter></SessionProvider>
      </ApiProvider>,
    );
    expect(await screen.findByText("Ждет решения статья")).toBeTruthy();
    expect(await screen.findByText({
      scheduled: /сохранены до начала работ/, paused: /сохранены на время паузы/, setup: /Согласование пока недоступно/,
      awaiting_payment: /только для просмотра/, completed: /сохранена история статей/,
    }[promotion])).toBeTruthy();
    expect(screen.getByText("На согласовании", { selector: ".badge" })).toBeTruthy();
    expect(screen.getByText("Запланирована ранее")).toBeTruthy();
    expect(screen.getByRole("link", { name: /Раздел сайта/ })).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/вашего решения|Выйдет|Поставьте на сайт|Подключить блог/i);
  });
});
