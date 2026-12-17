import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, BlogPlace, Engine, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { CONSENT_VERSION } from "../repoAccess";
import Connect from "./Connect";

// Issue #567: шаг «Доступ» у Тильды, Битрикса, «другого» и «не знаю» ведет к блогу на поддомене и говорит простыми словами, как выходят статьи.

// По умолчанию клиент уже ответил «на поддомене» (решение 768): тесты блога ниже проверяют путь поддомена. Без ответа: place null.
const meWith = (engine: Engine, place: BlogPlace | null = "subdomain", blogUrl: string | null = null): Me => ({
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
  site: { url: "https://ventprom.example", engine, metrika_counter_id: null, webmaster_host_id: null, blog_place: place, blog_url: blogUrl },
});
const blogView = (over: Record<string, unknown> = {}) => ({
  configured: false,
  enabled: false,
  state: "not_configured",
  host: null,
  suggested_host: "blog.ventprom.example",
  site_url: "https://ventprom.example",
  description: "",
  metrika_id: null,
  indexable: true,
  issues: [],
  records: null,
  primary_records: "cname",
  ownership: { verified: false, verified_at: null, method: null },
  dns: { status: null, checked_at: null, problems: [] },
  ...over,
});

function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.pathname + loc.search}</span>;
}
function Ready() {
  const { state } = useSession();
  if (state.status !== "ready") return null;
  return (
    <>
      <Where />
      <Connect />
    </>
  );
}
async function show(me: Me, path: string, over: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn(async () => me),
    getProbe: vi.fn().mockResolvedValue(null),
    getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }),
    getRepoAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, consent_version: "v" }),
    getBlog: vi.fn().mockResolvedValue(blogView()),
    saveBlogPlace: vi.fn(),
    saveSite: vi.fn(),
    ...over,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}

describe("шаг «Доступ» у сайта не на WordPress", () => {
  beforeEach(() => window.localStorage.clear());

  it.each(["tilda", "bitrix", "other", "unknown"] as const)("%s: заголовок про статьи, блог на поддомене на этом же шаге, пароли не просим", async (engine) => {
    await show(meWith(engine), "/connect?step=access");
    await screen.findByRole("heading", { name: "Как будут выходить статьи" });
    expect(screen.getByText(/Мы не заходим в сайт и пароли у вас не просим/)).toBeTruthy();
    // карточка блога встроена в шаг: клиенту не нужно искать ее в «Настройках»
    expect(await screen.findByRole("heading", { name: "Блог на вашем поддомене" })).toBeTruthy();
    expect(screen.queryByText(/отмечается у нас вручную/)).toBeNull();
    expect(screen.queryByText(/Напишите нам/)).toBeNull();
    expect(screen.queryByRole("heading", { name: "Доступ к сайту для публикации" })).toBeNull();
  });

  it("падежи в инструкции: «для Тильды», «для Битрикса»", async () => {
    await show(meWith("tilda"), "/connect?step=access");
    expect(await screen.findByRole("link", { name: "Инструкция для Тильды" })).toBeTruthy();
  });
  it("Битрикс: «для Битрикса»", async () => {
    await show(meWith("bitrix"), "/connect?step=access");
    expect(await screen.findByRole("link", { name: "Инструкция для Битрикса" })).toBeTruthy();
  });

  it("«Не знаю»: объясняет, что это не мешает, и ведет к блогу", async () => {
    await show(meWith("unknown"), "/connect?step=access");
    expect(await screen.findByText(/Вы не знаете, на чем сделан сайт: это не мешает/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Инструкция: блог на поддомене" })).toBeTruthy();
    await screen.findByRole("heading", { name: "Блог на вашем поддомене" });
  });

  it("вступление шага не обещает число записей: сколько их, говорит карточка блога", async () => {
    await show(meWith("tilda"), "/connect?step=access");
    await screen.findByRole("heading", { name: "Блог на вашем поддомене" });
    expect(screen.queryByText(/Добавляете одну или две записи/)).toBeNull();
    expect(screen.queryByText(/одну запись \(иногда две\)/)).toBeNull();
  });

  it("полоса помощника у такого сайта подписана «Статьи» и показывает пропуск блога", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["blog"]');
    await show(meWith("tilda"), "/connect?step=access&guided=1");
    const bar = await screen.findByRole("list", { name: "Шаги подключения" });
    expect(within(bar).getByRole("button", { name: "Статьи, пропущено" })).toBeTruthy();
    expect(within(bar).queryByRole("button", { name: /^Доступ/ })).toBeNull();
  });

  it("WordPress остается как был: пароль приложения, блога на шаге нет", async () => {
    const api = await show(meWith("wordpress"), "/connect?step=access");
    await screen.findByRole("heading", { name: "Доступ к сайту для публикации" });
    expect(screen.getByRole("link", { name: "Инструкция для WordPress" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Как будут выходить статьи" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Блог на вашем поддомене" })).toBeNull();
    expect(api.getBlog).not.toHaveBeenCalled();
  });

  it("«Пропустить» ставит пометку блога, а не доступа, и ведет к итогу", async () => {
    await show(meWith("tilda"), "/connect?step=access&guided=1");
    await screen.findByRole("heading", { name: "Как будут выходить статьи" });
    await userEvent.click(screen.getByRole("button", { name: "Пропустить, подключу позже" }));
    await screen.findByRole("heading", { name: "Подключение сохранено" });
    expect(JSON.parse(window.localStorage.getItem("echo.connections.skipped.v1:c1") ?? "[]")).toEqual(["blog"]);
    expect(await screen.findByText(/Статьи: блог не подключен \(пропущено\), пока статьи не выйдут/)).toBeTruthy();
  });
});

describe("итог мастера называет способ публикации", () => {
  beforeEach(() => window.localStorage.clear());
  const done = "/connect?step=done";

  it("Тильда, блог подтвержден: адрес блога и «домен подтвержден»", async () => {
    await show(meWith("tilda"), done, { getBlog: vi.fn().mockResolvedValue(blogView({ configured: true, enabled: true, state: "ready", host: "blog.ventprom.example" })) });
    expect(await screen.findByText("Статьи: выходят в блоге blog.ventprom.example, домен подтвержден")).toBeTruthy();
  });
  it("Тильда, домен ждет подтверждения", async () => {
    await show(meWith("tilda"), done, { getBlog: vi.fn().mockResolvedValue(blogView({ configured: true, enabled: true, state: "unverified", host: "blog.ventprom.example" })) });
    expect(await screen.findByText("Статьи: выйдут в блоге на вашем домене, ждем подтверждения домена")).toBeTruthy();
  });
  it("Тильда, блог не подключен: прямо говорим, что статьи пока не выйдут", async () => {
    await show(meWith("tilda"), done);
    expect(await screen.findByText("Статьи: блог на вашем домене не подключен, пока статьи не выйдут")).toBeTruthy();
  });
  it("сбой ответа о блоге: «нет данных», а не «не подключен»", async () => {
    await show(meWith("bitrix"), done, { getBlog: vi.fn().mockRejectedValue(new Error("500")) });
    expect(await screen.findByText("Статьи: состояние блога: нет данных")).toBeTruthy();
  });
  it("итог: пометка «access» от прежней версии у сайта не на WordPress тоже читается как пропуск", async () => {
    window.localStorage.setItem("echo.connections.skipped.v1:c1", '["access"]');
    await show(meWith("tilda"), done);
    expect(await screen.findByText("Статьи: блог не подключен (пропущено), пока статьи не выйдут; подключить можно позже")).toBeTruthy();
  });
  it("WordPress, ответ о доступе еще не пришел или сбой: «нет данных», а не «не выдан»", async () => {
    await show(meWith("wordpress"), done, { getWordPressAccess: vi.fn().mockRejectedValue(new Error("500")) });
    expect(await screen.findByText("Статьи: выходят на ваш сайт WordPress, состояние доступа: нет данных")).toBeTruthy();
  });
  it("WordPress: доступ выдан", async () => {
    await show(meWith("wordpress"), done, { getWordPressAccess: vi.fn().mockResolvedValue({ status: "connected" }) });
    expect(await screen.findByText("Статьи: выходят на ваш сайт WordPress, доступ выдан")).toBeTruthy();
  });
  it("WordPress: доступ не выдан, без него статьи не выйдут", async () => {
    await show(meWith("wordpress"), done);
    await waitFor(() => expect(screen.getByText(/Статьи: выходят на ваш сайт WordPress, доступ пока не выдан/)).toBeTruthy());
    const li = screen.getByText(/^Сайт: /).closest("ul")!;
    expect(within(li).getAllByRole("listitem").length).toBeGreaterThanOrEqual(4);
  });
});

describe("шаг «Доступ» у сайта из репозитория GitHub (решение 131)", () => {
  beforeEach(() => window.localStorage.clear());
  it("static без ответа: шаг про репозиторий и токен GitHub, поддомен не предлагается", async () => {
    const api = await show(meWith("static", null), "/connect?step=access");
    await screen.findByRole("heading", { name: "Как будут выходить статьи" });
    await waitFor(() => expect(api.getRepoAccess).toHaveBeenCalled());
    expect(screen.getByText(/запросом на слияние/)).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Доступ к сайту для публикации" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Блог на вашем поддомене" })).toBeNull();
    expect(api.getBlog).not.toHaveBeenCalled();
    expect(screen.getByRole("group", { name: "Где будут выходить статьи?" })).toBeTruthy();
  });
  it("static и раздел сайта: адрес раздела в тексте и в задании для ИИ, записей домена нет", async () => {
    const api = await show(meWith("static", "path", "https://ventprom.example/blog/"), "/connect?step=access", {
      getRepoAccess: vi.fn().mockResolvedValue({ status: "none", reason: null, consent_version: CONSENT_VERSION }),
    });
    await screen.findByRole("heading", { name: "Как будут выходить статьи" });
    await waitFor(() => expect(api.getRepoAccess).toHaveBeenCalled());
    expect(screen.getAllByText("https://ventprom.example/blog/").length).toBeGreaterThan(0);
    const task = await screen.findByText(/Задание: помочь владельцу выдать Echo AI доступ к репозиторию/);
    expect(task.textContent).toContain("Статьи будут выходить в разделе https://ventprom.example/blog/");
    expect(task.textContent).not.toMatch(/blog\.ventprom|A-запис|CNAME|TXT/);
    // состояние блога читаем только чтобы показать включенный остаток (решение 768); не заводился: карточки нет
    await waitFor(() => expect(api.getBlog).toHaveBeenCalled());
    expect(screen.queryByRole("heading", { name: "Блог на вашем поддомене" })).toBeNull();
  });
  it("static, но клиент выбрал поддомен: блог на поддомене, без токена GitHub", async () => {
    await show(meWith("static", "subdomain"), "/connect?step=access");
    await screen.findByRole("heading", { name: "Блог на вашем поддомене" });
    expect(screen.queryByText(/Создайте токен на GitHub/)).toBeNull();
  });
  it("WordPress без выданного доступа к репозиторию: карточки репозитория нет", async () => {
    await show(meWith("wordpress"), "/connect?step=access");
    await screen.findByRole("heading", { name: "Доступ к сайту для публикации" });
    expect(screen.queryByText(/репозитор/i)).toBeNull();
  });
  it("после смены движка остаток доступа к репозиторию виден и его можно отключить", async () => {
    await show(meWith("wordpress"), "/connect?step=access", {
      getRepoAccess: vi.fn().mockResolvedValue({ status: "active", reason: null, repo: "o/r", token_mask: "…abcd", expires_at: null, checked_at: null, format: null, consent_version: "v" }),
    });
    await screen.findByRole("heading", { name: "Доступ к сайту для публикации" });
    expect(await screen.findByRole("button", { name: /Отключить/ })).toBeTruthy();
  });
});

describe("вопрос «Где будут выходить статьи?» (решение 768)", () => {
  beforeEach(() => window.localStorage.clear());

  it.each(["tilda", "bitrix", "other", "unknown"] as const)("%s без ответа: только вопрос, поддомен и записи домена не показываем", async (engine) => {
    const api = await show(meWith(engine, null), "/connect?step=access");
    await screen.findByRole("group", { name: "Где будут выходить статьи?" });
    expect(screen.queryByRole("heading", { name: "Блог на вашем поддомене" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Скопировать для ИИ" })).toBeNull();
    expect(screen.queryByText(/159\.194|A-запис|CNAME/)).toBeNull();
    expect(api.getBlog).not.toHaveBeenCalled();
    // варианты с примерами на домене клиента
    expect(screen.getByText(/например ventprom\.example\/blog\//)).toBeTruthy();
    expect(screen.getByText(/например blog\.ventprom\.example/)).toBeTruthy();
    expect(screen.getByText(/Пока вы не ответили, где выходят статьи/)).toBeTruthy();
  });

  it("проверка сайта нашла раздел /blog/: первый вариант отмечен, адрес подставлен, сохраняется ответ клиента", async () => {
    const saved = { url: "https://ventprom.example", engine: "unknown", metrika_counter_id: null, webmaster_host_id: null, blog_place: "path", blog_url: "https://ventprom.example/blog/" };
    const api = await show(meWith("unknown", null), "/connect?step=access", {
      getProbe: vi.fn().mockResolvedValue({ status: "ok", url: "https://ventprom.example", engine: "unknown", counters: { status: "not_in_html", ids: [] }, blog: { status: "found", url: "https://ventprom.example/blog/", via: "link" } }),
      saveBlogPlace: vi.fn().mockResolvedValue(saved),
    });
    const path = await screen.findByRole("radio", { name: /В разделе моего сайта/ });
    await waitFor(() => expect((path as HTMLInputElement).checked).toBe(true));
    expect((screen.getByLabelText("Адрес раздела, где выходят статьи") as HTMLInputElement).value).toBe("https://ventprom.example/blog/");
    expect(screen.getByText(/Проверка сайта нашла раздел https:\/\/ventprom\.example\/blog\//)).toBeTruthy();
    expect(api.saveBlogPlace).not.toHaveBeenCalled(); // подсказка сама ничего не сохраняет
    api.me.mockResolvedValue(meWith("unknown", "path", "https://ventprom.example/blog/"));
    await userEvent.click(screen.getByRole("button", { name: "Сохранить ответ" }));
    expect(api.saveBlogPlace).toHaveBeenCalledWith("path", "https://ventprom.example/blog/");
    expect(await screen.findByText(/Статьи будут выходить в разделе/)).toBeTruthy();
  });

  it("раздел сайта на движке без канала: публикует клиент, задание для ИИ про раздел, без записей домена и поддомена", async () => {
    const api = await show(meWith("unknown", "path", "https://ventprom.example/blog/"), "/connect?step=access");
    await screen.findByText(/Статьи будут выходить в разделе/);
    expect(screen.getByText(/Статьи выходят:/).textContent).toContain("в разделе вашего сайта https://ventprom.example/blog/");
    const task = screen.getByText(/Задание: помочь Echo AI публиковать статьи в разделе https:\/\/ventprom\.example\/blog\//);
    expect(task.textContent).not.toMatch(/Другое|Не знаю/); // движок «Другое» и «Не знаю» о сайте ничего не говорит
    expect(screen.queryByText(/\(Другое\)|\(Не знаю\)/)).toBeNull();
    expect(task.textContent).not.toMatch(/blog\.ventprom|A-запис|CNAME|TXT|пароль приложения/);
    await waitFor(() => expect(api.getBlog).toHaveBeenCalled());
    expect(screen.queryByRole("heading", { name: "Блог на вашем поддомене" })).toBeNull();
  });

  it("раздел сайта: «Да, сайт из репозитория GitHub» сохраняет движок static", async () => {
    const api = await show(meWith("unknown", "path", "https://ventprom.example/blog/"), "/connect?step=access", {
      saveSite: vi.fn().mockResolvedValue({}),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Да, сайт из репозитория GitHub" }));
    expect(api.saveSite).toHaveBeenCalledWith({ url: "https://ventprom.example", engine: "static", metrika_counter_id: null, webmaster_host_id: null });
  });

  it("блога нет: объясняем блог на поддомене и показываем его карточку", async () => {
    await show(meWith("tilda", "none"), "/connect?step=access");
    expect(await screen.findByText(/Блога нет, это не мешает/)).toBeTruthy();
    await screen.findByRole("heading", { name: "Блог на вашем поддомене" });
  });

  it("ответ можно изменить: «Изменить» открывает вопрос с сохраненным вариантом", async () => {
    await show(meWith("tilda"), "/connect?step=access");
    await userEvent.click(await screen.findByRole("button", { name: "Изменить" }));
    expect((screen.getByRole("radio", { name: /На поддомене/ }) as HTMLInputElement).checked).toBe(true);
  });

  const probeWith = (blog: Record<string, unknown>) => vi.fn().mockResolvedValue({ status: "ok", url: "https://ventprom.example", engine: "unknown", counters: { status: "not_in_html", ids: [] }, blog });
  const checked = () => screen.getAllByRole("radio").filter((r) => (r as HTMLInputElement).checked);

  it("проверка нашла блог на поддомене: ни один вариант не отмечен, сказано, что в чужой блог не публикуем", async () => {
    await show(meWith("unknown", null), "/connect?step=access", { getProbe: probeWith({ status: "subdomain_found", url: "https://blog.ventprom.example/", via: "subdomain" }) });
    expect(await screen.findByText(/Публиковать в ваш собственный блог на поддомене мы пока не умеем/)).toBeTruthy();
    expect(screen.getByText(/например news\.ventprom\.example/)).toBeTruthy();
    expect(checked()).toEqual([]);
  });

  it("проверка не нашла ссылки на блог: «Блога пока нет» не отмечается сам, только сведение", async () => {
    await show(meWith("unknown", null), "/connect?step=access", { getProbe: probeWith({ status: "none", url: null, via: null }) });
    expect(await screen.findByText(/Проверка сайта не нашла ссылки на блог/)).toBeTruthy();
    expect(checked()).toEqual([]);
  });

  it("сайт из репозитория с ответом «на поддомене», а доступ к репозиторию остался: он виден, сказано, что статьи ждут", async () => {
    await show(meWith("static", "subdomain"), "/connect?step=access", {
      getRepoAccess: vi.fn().mockResolvedValue({ status: "active", reason: null, repo: "o/r", token_mask: "…abcd", expires_at: null, checked_at: null, format: null, consent_version: CONSENT_VERSION }),
    });
    expect(await screen.findByText(/а доступ к репозиторию сайта еще подключен/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Отключить/ })).toBeTruthy();
    await screen.findByRole("heading", { name: "Блог на вашем поддомене" });
  });

  it("раздел сайта, а блог на поддомене включен: карточка блога видна с объяснением и открытыми настройками", async () => {
    await show(meWith("tilda", "path", "https://ventprom.example/blog/"), "/connect?step=access", {
      getBlog: vi.fn().mockResolvedValue(blogView({ configured: true, enabled: true, state: "ready", host: "blog.ventprom.example", ownership: { verified: true, verified_at: null, method: "cname" } })),
    });
    expect(await screen.findByText(/а блог на поддомене еще работает/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Выключить блог" })).toBeTruthy();
  });

  it("раздел сайта, блог начат, но не подтвержден: карточка для выключения без «статьи ждут»", async () => {
    await show(meWith("tilda", "path", "https://ventprom.example/blog/"), "/connect?step=access", {
      getBlog: vi.fn().mockResolvedValue(blogView({ configured: true, enabled: true, state: "unverified", host: "blog.ventprom.example" })),
    });
    const leftover = (await screen.findByText(/Дополнительно: блог на поддомене blog\.ventprom\.example/)).closest("details")!;
    expect(leftover.hasAttribute("open")).toBe(false); // свернут
    expect(within(leftover).getByText(/начат, но не подключен и для статей не нужен/)).toBeTruthy();
    expect(screen.queryByText(/статьи ждут/)).toBeNull();
    // не шаг: ни статуса ожидания, ни записей домена, ни задания для ИИ
    expect(screen.queryByText("Ждет подтверждения домена")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Блог на вашем поддомене" })).toBeNull();
    expect(screen.queryByText(/добавьте .*запис/i)).toBeNull();
    expect(screen.queryByText(/Скопировать для ИИ.*поддомен|blog\.ventprom\.example\/ \(страницы блога/)).toBeNull();
    expect(screen.getAllByRole("button", { name: "Скопировать для ИИ" }).length).toBe(1); // только задание про раздел сайта
    expect(within(leftover).getByRole("button", { name: "Выключить блог" })).toBeTruthy();
  });

  it("движок сменили с репозитория на Тильду, доступ к репозиторию сохранен: шаг ведет по репозиторию, не «ставите вы»", async () => {
    await show({ ...meWith("tilda", "path", "https://ventprom.example/blog/"), site: { ...meWith("tilda", "path", "https://ventprom.example/blog/").site!, repo_kept: true } }, "/connect?step=access", {
      getRepoAccess: vi.fn().mockResolvedValue({ status: "active", reason: null, repo: "o/r", token_mask: "…abcd", expires_at: null, checked_at: null, format: null, consent_version: CONSENT_VERSION }),
    });
    expect(await screen.findByText(/статья приходит в ваш репозиторий запросом на слияние/)).toBeTruthy();
    expect(screen.queryByText(/на сайт ее ставите вы/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Да, сайт из репозитория GitHub" })).toBeNull();
  });

  it("раздел сайта, блог выключен или не заводился: карточки блога нет", async () => {
    const api = await show(meWith("tilda", "path", "https://ventprom.example/blog/"), "/connect?step=access", {
      getBlog: vi.fn().mockResolvedValue(blogView({ configured: true, enabled: false, state: "disabled", host: "blog.ventprom.example" })),
    });
    await screen.findByText(/Статьи будут выходить в разделе/);
    await waitFor(() => expect(api.getBlog).toHaveBeenCalled());
    expect(screen.queryByRole("heading", { name: "Блог на вашем поддомене" })).toBeNull();
  });

  it("итог мастера без ответа просит ответить, а не подключить поддомен", async () => {
    await show(meWith("tilda", null), "/connect?step=done");
    expect(await screen.findByText("Статьи: не выбрано, где они выходят; ответьте на шаге «Как будут выходить статьи»")).toBeTruthy();
  });
  it("итог мастера у раздела сайта: адрес раздела, ставит клиент", async () => {
    await show(meWith("tilda", "path", "https://ventprom.example/blog/"), "/connect?step=done");
    expect(await screen.findByText("Статьи: выходят в разделе https://ventprom.example/blog/, ставите их вы и указываете адрес страницы")).toBeTruthy();
  });
});
