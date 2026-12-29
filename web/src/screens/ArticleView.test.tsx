import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, Link } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import type { Api, Project } from "../api/types";
import { createMockApi } from "../api/mock";
import { ApiProvider } from "../api/context";
import { ApiRequestError } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import ArticleView from "./ArticleView";
import Articles from "./Articles";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

function setup(wrap?: (api: Api) => Api, scenario = "connected", promotion?: Project["promotion"]) {
  const base = createMockApi(memoryStorage(), `?mock=${scenario}&mock_login=1${promotion ? "&mock_promotion=" + promotion : ""}`);
  const api = wrap ? wrap(base) : base;
  return render(
    <ApiProvider api={api}>
      <SessionProvider>
        <Ready>
          <MemoryRouter initialEntries={["/articles/a1"]}>
            <Link to="/articles/a2">к второй</Link>
            <Routes>
              <Route path="/articles/:id" element={<ArticleView />} />
            </Routes>
          </MemoryRouter>
        </Ready>
      </SessionProvider>
    </ApiProvider>,
  );
}

describe("статья на утверждение", () => {
  it.each(["scheduled", "paused", "setup", "completed", "awaiting_payment"] as const)("при %s показывает текст без призыва к решению", async (promotion) => {
    setup(undefined, "connected", promotion);
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect(screen.getByText("На согласовании")).toBeTruthy();
    expect(screen.getByRole("table")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Утвердить|Попросить правки/ })).toBeNull();
    expect(document.body.textContent).not.toMatch(/вашего решения|Выйдет|Подключить блог/i);
  });

  it("утверждение меняет статус, а переход на другую статью показывает ее, а не прежнюю", async () => {
    setup();
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    await userEvent.click(screen.getByRole("button", { name: "Утвердить" }));
    await screen.findAllByText("Утверждена");
    await userEvent.click(screen.getByText("к второй"));
    await screen.findByRole("heading", { name: /Как выбрать приточную/ });
    expect(screen.getByRole("button", { name: "Утвердить" })).toBeTruthy();
  });

  it.each([true, false])("чувствительная тема %s: сказано, почему статья ждет решения", async (sensitive) => {
    setup((api) => ({ ...api, getArticle: async (id) => ({ ...(await api.getArticle(id)), sensitive }) }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect(screen.queryAllByText(/без вашего решения статья не выйдет/)).toHaveLength(sensitive ? 1 : 0);
  });

  /** Просьбы к нейросети кончились: остается просьба к нам. */
  const noAsks = (api: Api, extra = {}): Api => ({ ...api, getArticle: async (id) => { const a = await api.getArticle(id); return { ...a, ...extra, site_draft: a.site_draft && { ...a.site_draft, left: 0 } }; } });

  it.each([true, false])("статья выйдет сама (%s): правим текст на месте, «Попросить правки» второй раз не предлагаем", async (auto_accept) => {
    setup((api) => ({ ...api, getArticle: async (id) => ({ ...(await api.getArticle(id)), auto_accept }) }));
    expect(await screen.findByRole("button", { name: "Перегенерировать статью" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Попросить правки" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Утвердить" }) === null).toBe(auto_accept);
  });

  it("статья выйдет сама: утверждать не просим, правки отправить можно", async () => {
    setup((api) => noAsks(api, { auto_accept: true }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect(screen.queryByRole("button", { name: "Утвердить" })).toBeNull();
    expect(screen.getByRole("button", { name: "Попросить правки" })).toBeTruthy();
    expect(screen.getByText("Утверждать не нужно. Решите до выхода.")).toBeTruthy();
  });

  it.each(["connected", "staff"])("«Описание для поиска» только у команды: %s", async (scenario) => {
    setup(undefined, scenario);
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect(screen.queryAllByText(/^Описание для поиска/)).toHaveLength(scenario === "staff" ? 1 : 0);
  });

  it("правки без комментария не отправляются", async () => {
    setup(noAsks);
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    await userEvent.click(screen.getByRole("button", { name: "Попросить правки" }));
    await userEvent.click(screen.getByRole("button", { name: "Отправить правки" }));
    expect(screen.getByRole("alert").textContent).toContain("комментарий");
  });

  it("решение уходит с версией текста из карточки", async () => {
    const calls: unknown[] = [];
    setup((api) => ({ ...api, decideArticle: vi.fn(async (id, d) => { calls.push(d); return api.decideArticle(id, d); }) }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    await userEvent.click(screen.getByRole("button", { name: "Утвердить" }));
    await screen.findAllByText("Утверждена");
    expect(calls).toEqual([{ decision: "approve", content_sha256: "mock-a1-v1" }]);
  });

  it("остановка работ в другой вкладке оставляет текст и убирает повторное утверждение даже при сбое обновления", async () => {
    const decideArticle = vi.fn().mockRejectedValue(new ApiRequestError("work_unavailable", 409));
    setup((api) => ({
      ...api, decideArticle,
      me: vi.fn().mockImplementationOnce(() => api.me()).mockRejectedValue(new Error("network")),
    }));
    await userEvent.click(await screen.findByRole("button", { name: "Утвердить" }));
    expect(await screen.findByText(/Статья не утверждена/)).toBeTruthy();
    expect(screen.getByRole("table")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Утвердить" })).toBeNull();
    expect(screen.queryByText(/Ждет вашего решения/)).toBeNull();
    expect(decideArticle).toHaveBeenCalledTimes(1);
  });

  it("устаревшая версия: сообщение и перезагрузка карточки", async () => {
    let first = true;
    setup((api) => ({
      ...api,
      decideArticle: async (id, d) => {
        if (first) { first = false; throw new ApiRequestError("stale_version", 409); }
        return api.decideArticle(id, d);
      },
    }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    await userEvent.click(screen.getByRole("button", { name: "Утвердить" }));
    expect((await screen.findByText(/Текст изменился/)).textContent).toContain("Текст изменился");
    // карточка перезагружается (на миг показывается загрузка): ждем кнопку, а не требуем ее мгновенно
    expect(await screen.findByRole("button", { name: "Утвердить" })).toBeTruthy();
  });

  it("снятая статья (409 withdrawn): сообщение и перезагрузка карточки", async () => {
    let first = true;
    setup((api) => ({
      ...api,
      decideArticle: async (id, d) => {
        if (first) { first = false; throw new ApiRequestError("withdrawn", 409); }
        return api.decideArticle(id, d);
      },
    }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    await userEvent.click(screen.getByRole("button", { name: "Утвердить" }));
    expect((await screen.findByText(/уже не ждет решения/)).textContent).toContain("уже не ждет решения");
    expect(await screen.findByRole("button", { name: "Утвердить" })).toBeTruthy();
  });

  it("мок отклоняет решение по чужой версии", async () => {
    const api = createMockApi(memoryStorage(), "?mock=connected&mock_login=1");
    await api.me();
    await expect(api.decideArticle("a1", { decision: "approve", content_sha256: "old" })).rejects.toMatchObject({ code: "stale_version" });
  });

  it("таблица статьи показывается таблицей, адрес ссылки виден в ячейке", async () => {
    setup();
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    const table = screen.getByRole("table");
    expect(table.querySelectorAll("th").length).toBe(2);
    expect(table.querySelectorAll("tbody tr").length).toBe(2);
    expect(table.textContent).toContain("https://example.org/norms");
  });

  it("участник без роли владельца читает статью, но кнопок решения не видит", async () => {
    setup(undefined, "member");
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect(screen.queryByRole("button", { name: "Утвердить" })).toBeNull();
    expect(screen.getByText(/принимает только владелец кабинета/)).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Согласование" })).toBeTruthy();
    expect(screen.getByText("На согласовании")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/вашего решения|Ваше решение/i);
  });

  it("до старта участник видит сохраненную статью без просьбы принять решение и условий договора", async () => {
    setup(undefined, "member", "scheduled");
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect(screen.getByText("На согласовании")).toBeTruthy();
    expect(screen.getByRole("table")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/вашего решения|принимает только владелец|выйдет|начало работ|оплат/i);
  });

  it.each(["scheduled", "setup", "awaiting_payment", "completed", "paused", "finishing", "enabled"])(
    "демо не раскрывает участнику состояние %s и не останавливает сдачу остатка", async (state) => {
      const api = createMockApi(memoryStorage(), `?mock=member&mock_login=1&mock_promotion=${state}`);
      const current = (await api.me())?.projects?.find((p) => p.current);
      expect(current?.role).toBe("member");
      if (state === "finishing" || state === "enabled") expect(current).not.toHaveProperty("promotion");
      else expect(current?.promotion).toBe("paused");
    },
  );

  it("version_required ведет себя как устаревшая версия: перезагрузка и предупреждение", async () => {
    let first = true;
    setup((api) => ({
      ...api,
      decideArticle: async (id, d) => {
        if (first) { first = false; throw new ApiRequestError("version_required", 400); }
        return api.decideArticle(id, d);
      },
    }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    await userEvent.click(screen.getByRole("button", { name: "Утвердить" }));
    await screen.findByText(/Текст изменился/);
  });

  it("предупреждение не переезжает на другую статью", async () => {
    let first = true;
    setup((api) => ({
      ...api,
      decideArticle: async (id, d) => {
        if (first) { first = false; throw new ApiRequestError("stale_version", 409); }
        return api.decideArticle(id, d);
      },
    }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    await userEvent.click(screen.getByRole("button", { name: "Утвердить" }));
    await screen.findByText(/Текст изменился/);
    await userEvent.click(screen.getByText("к второй"));
    await screen.findByRole("heading", { name: /Как выбрать приточную/ });
    expect(screen.queryByText(/Текст изменился/)).toBeNull();
  });

  it("мок как сервер: без версии 400 version_required", async () => {
    const api = createMockApi(memoryStorage(), "?mock=connected&mock_login=1");
    await api.me();
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    await expect(api.decideArticle("a1", { decision: "approve" } as any)).rejects.toMatchObject({ code: "version_required", status: 400 });
  });
});

describe("утвержденная статья без площадки (Issue #574)", () => {
  function open(path: string, element: React.ReactNode, route: string, scenario = "connected") {
    const api = createMockApi(memoryStorage(), `?mock=${scenario}&mock_login=1`);
    render(
      <ApiProvider api={api}>
        <SessionProvider>
          <Ready>
            <MemoryRouter initialEntries={[path]}>
              <Routes>
                <Route path={route} element={element} />
              </Routes>
            </MemoryRouter>
          </Ready>
        </SessionProvider>
      </ApiProvider>,
    );
  }

  it("карточка: «Не выйдет, пока не подключен блог», бейдж «Ждет подключения блога», кнопка на шаг «Доступ», даты «Выйдет» нет", async () => {
    open("/articles/a6", <ArticleView />, "/articles/:id");
    await screen.findByRole("heading", { name: /Как проверить вентиляцию склада/ });
    expect(await screen.findByText(/Статья готова, но не выйдет, пока блог не подключен/)).toBeTruthy();
    expect(screen.getAllByText("Ждет подключения блога").length).toBeGreaterThan(0);
    expect(screen.getByText("Не выйдет, пока не подключен блог")).toBeTruthy();
    expect(screen.queryByText(/Выйдет:/)).toBeNull();
    expect(screen.getByRole("link", { name: "Подключить блог" }).getAttribute("href")).toBe("/connect?step=access");
  });

  it("не владелец видит причину, но кнопки подключения нет: подключить может владелец", async () => {
    open("/articles/a6", <ArticleView />, "/articles/:id", "member");
    await screen.findByText(/Статья готова, но не выйдет, пока блог не подключен/);
    expect(screen.queryByRole("link", { name: "Подключить блог" })).toBeNull();
    expect(screen.getByText("Подключить доступ может владелец проекта.")).toBeTruthy();
  });

  it("карточка запланированной статьи с рабочей площадкой: дата «Выйдет», предупреждения нет", async () => {
    open("/articles/a4", <ArticleView />, "/articles/:id");
    await screen.findByRole("heading", { name: /Когда менять фильтры/ });
    expect(screen.getByText(/Выйдет:/)).toBeTruthy();
    expect(screen.queryByText(/не выйдет/)).toBeNull();
    expect(screen.queryByRole("link", { name: "Подключить блог" })).toBeNull();
  });

  it("список: у статьи без площадки «Не выйдет», у статьи с площадкой дата", async () => {
    open("/articles", <Articles />, "/articles");
    await userEvent.click(await screen.findByRole("button", { name: /^Подготовка \d/ }));
    const blocked = (await screen.findByText(/Как проверить вентиляцию склада/)).closest("a")!;
    expect(blocked.textContent).toContain("Не выйдет, пока не подключен блог");
    expect(blocked.textContent).toContain("Ждет подключения блога");
    const planned = screen.getByText(/Когда менять фильтры/).closest("a")!;
    expect(planned.textContent).toContain("Выйдет:");
    expect(planned.textContent).toContain("В расписании");
  });

  it("возврат из статьи, открытой из публикаций, сохраняет выбранную вкладку", async () => {
    open("/articles/a4?section=published", <ArticleView />, "/articles/:id");
    await screen.findByRole("heading", { name: /Когда менять фильтры/ });
    expect(screen.getByRole("link", { name: "К списку" }).getAttribute("href")).toBe("/articles?section=published");
  });
});

function render2(status: string, wrap: (api: Api) => Api) {
  const patched = (api: Api): Api => wrap({ ...api, getArticle: async (id: string) => ({ ...(await api.getArticle(id)), status, publish_target: null }) } as Api);
  return setup(patched);
}

describe("статья в канале «репозиторий сайта» (решение 131)", () => {
  const withState = (patch: Record<string, unknown>) => (api: Api): Api => ({
    ...api,
    getArticle: async (id: string) => ({ ...(await api.getArticle(id)), ...patch }),
  });
  it("ждет слияния: статус, ссылка на запрос на слияние и честная заметка", async () => {
    setup(withState({ status: "awaiting_merge", site_state: { kind: "awaiting", merged: false, pr_url: "https://github.com/o/r/pull/7" } }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    const link = await screen.findByRole("link", { name: /запрос на слияние/i });
    expect(link.getAttribute("href")).toBe("https://github.com/o/r/pull/7");
    expect(link.getAttribute("rel")).toContain("noopener");
  });
  it("Тильда: запись в потоке есть, страница не подтверждена: заметка без ссылки на слияние", async () => {
    setup(withState({ status: "awaiting_page", site_state: { kind: "awaiting_page", mismatch: false, stuck: true } }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect(await screen.findByText(/за 6 часов не подтвердилась/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: /запрос на слияние/i })).toBeNull();
    expect(screen.queryByText(/Ссылки на запрос нет/)).toBeNull();
  });
  it("чужая ссылка не становится ссылкой", async () => {
    setup(withState({ status: "awaiting_merge", site_state: { kind: "awaiting", merged: false, pr_url: "javascript:alert(1)" } }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect(screen.queryByRole("link", { name: /запрос на слияние/i })).toBeNull();
  });
  it("формат не подтвержден: сказано, где видно, чего не хватает, а не «нет доступа»", async () => {
    setup(withState({ status: "approved", publish_target: { ready: false, kind: "repo", reason: "format_pending" } }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect((await screen.findByText(/после подтверждения формата \(папка/)).textContent).not.toMatch(/ничего не нужно/);
    expect(screen.queryByText(/Подключить блог/)).toBeNull();
  });
  it("Тильда подключена: блок ручной публикации не грузится, чтобы статья не вышла дважды", async () => {
    const calls = { tilda: 0, repo: 0 };
    setup((api) => ({ ...withState({ status: "approved", publish_target: { ready: true, kind: "tilda", reason: null } })(api), getManualState: async (id: string) => { calls.tilda += 1; return api.getManualState(id); } }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect(calls.tilda).toBe(0);
    setup((api) => ({ ...withState({ status: "approved", publish_target: { ready: true, kind: "repo", reason: null } })(api), getManualState: async (id: string) => { calls.repo += 1; return api.getManualState(id); } }));
    await vi.waitFor(() => expect(calls.repo).toBeGreaterThan(0)); // контроль: у другой площадки блок грузится
  });
  it("Тильда настраивается нами: одна честная плашка, без «нет доступа» и кнопки доступа", async () => {
    setup(withState({ status: "approved", publish_target: { ready: false, kind: "tilda", reason: "server_pending" } }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect((await screen.findByText(/мы еще настраиваем/)).closest("[data-server-pending]")).not.toBeNull();
    expect(screen.queryByText(/Подключить блог/)).toBeNull();
    expect(screen.queryByText(/Не выйдет, пока не подключен блог/)).toBeNull();
    expect(screen.getAllByText(/Ждет настройки Echo AI/).length).toBeGreaterThan(0);
  });
  it("Тильда подключена: ручной блок не грузится ни у утвержденной, ни у failed, ни у published (publish_target пуст)", async () => {
    for (const status of ["approved", "failed", "published"]) {
      let manual = 0;
      const { unmount } = render2(status, (api) => ({
        ...api,
        me: async () => { const m = await api.me(); return m && m.site ? { ...m, site: { ...m.site, tilda_connected: true } } : m; },
        getManualState: async (id: string) => { manual += 1; return api.getManualState(id); },
      }));
      await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
      expect(manual, status).toBe(0);
      unmount();
    }
  });
  it("Тильда и доступ к репозиторию одновременно: кнопки доступа нет, просим написать нам", async () => {
    setup(withState({ status: "approved", publish_target: { ready: false, kind: "tilda", reason: "needs_attention" } }));
    await screen.findByRole("heading", { name: /Расчет воздухообмена/ });
    expect(screen.queryByRole("link", { name: /Подключить блог/ })).toBeNull();
    expect(await screen.findByText(/напишите нам/)).toBeTruthy();
  });

  it("картинки статьи: обложка и картинка в тексте приходят через api и показываются с alt", async () => {
    const make = vi.fn(() => "blob:mock");
    const revoke = vi.fn();
    Object.assign(URL, { createObjectURL: make, revokeObjectURL: revoke });
    const base = createMockApi(memoryStorage(), "?mock=connected&mock_login=1");
    const getArticleMedia = vi.fn(base.getArticleMedia.bind(base));
    const api: Api = { ...base, getArticleMedia };
    render(
      <ApiProvider api={api}>
        <SessionProvider>
          <Ready>
            <MemoryRouter initialEntries={["/articles/a2"]}>
              <Routes>
                <Route path="/articles/:id" element={<ArticleView />} />
              </Routes>
            </MemoryRouter>
          </Ready>
        </SessionProvider>
      </ApiProvider>,
    );
    await screen.findByRole("heading", { name: /Как выбрать приточную/ });
    expect(await screen.findByAltText(/Приточная вентиляция в цехе/)).toBeTruthy();
    expect(await screen.findByAltText(/Схема подачи воздуха/)).toBeTruthy();
    expect(getArticleMedia).toHaveBeenCalledWith("a2", "cover.webp");
    expect(getArticleMedia).toHaveBeenCalledWith("a2", "scheme.webp");
  });
});
