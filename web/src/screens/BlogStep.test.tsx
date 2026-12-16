import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Engine, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Connect from "./Connect";

// Issue #567: шаг «Доступ» у Тильды, Битрикса, «другого» и «не знаю» ведет к блогу на поддомене и говорит простыми словами, как выходят статьи.

const meWith = (engine: Engine): Me => ({
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "v" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }],
  site: { url: "https://ventprom.example", engine, metrika_counter_id: null, webmaster_host_id: null },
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
    expect(screen.getByText(/мы не заходим в сайт, и пароли у вас не просим/)).toBeTruthy();
    // карточка блога встроена в шаг: клиенту не нужно искать ее в «Настройках»
    expect(await screen.findByRole("heading", { name: "Блог на вашем поддомене" })).toBeTruthy();
    expect(screen.queryByText(/отмечается у нас вручную/)).toBeNull();
    expect(screen.queryByText(/Напишите нам/)).toBeNull();
    expect(screen.queryByRole("heading", { name: "Доступ к сайту для публикации" })).toBeNull();
  });

  it("падежи в инструкции: «для Тильды», «для Битрикса», «на Тильде»", async () => {
    await show(meWith("tilda"), "/connect?step=access");
    expect(await screen.findByRole("link", { name: "Инструкция для Тильды" })).toBeTruthy();
    expect(screen.getByText(/Для сайта на Тильде/)).toBeTruthy();
  });
  it("Битрикс: «для Битрикса»", async () => {
    await show(meWith("bitrix"), "/connect?step=access");
    expect(await screen.findByRole("link", { name: "Инструкция для Битрикса" })).toBeTruthy();
    expect(screen.getByText(/Для сайта на Битриксе/)).toBeTruthy();
  });

  it("«Не знаю»: объясняет, что это не мешает, и ведет к блогу", async () => {
    await show(meWith("unknown"), "/connect?step=access");
    expect(await screen.findByText(/это не мешает, блог на своем адресе подходит любому сайту/)).toBeTruthy();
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
  it("static: шаг про репозиторий, токен GitHub, блог только под спойлером", async () => {
    const api = await show(meWith("static"), "/connect?step=access");
    await screen.findByRole("heading", { name: "Как будут выходить статьи" });
    await waitFor(() => expect(api.getRepoAccess).toHaveBeenCalled());
    expect(screen.getByText(/запросом на слияние/)).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Доступ к сайту для публикации" })).toBeNull();
    expect(screen.getByText("Не хотите давать доступ к репозиторию?")).toBeTruthy();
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
