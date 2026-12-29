import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Connection, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { ApiRequestError } from "../api/types";
import { SUPPORT_EMAIL } from "../config";
import { TOPICS } from "../help";
import { ToastHost } from "../ui/kit";
import Help from "./Help";
import Layout from "./Layout";

const base: Me = {
  user: { id: "u", display_name: "Иван Петров", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c1", name: "ВентПром", slug: "ventprom" },
  platform_role: "client",
  membership_role: "owner",
  admin_sections: [],
  connections: [],
  site: { url: "https://ventprom.example", engine: "tilda", blog_place: "subdomain", metrika_counter_id: null, webmaster_host_id: null },
};

function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.pathname + loc.search}</span>;
}
function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

function show(me: Me, path: string, tree: "help" | "layout" = "help", over: Record<string, unknown> = {}) {
  const api = { me: vi.fn().mockResolvedValue(me), getWordPressAccess: vi.fn().mockResolvedValue({ status: "not_connected" }), getBlog: vi.fn().mockResolvedValue({ configured: false, state: "not_configured", host: null }), ...over };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}>
          <Ready>
            <Where />
            {tree === "help" ? (
              <Help />
            ) : (
              <Routes>
                <Route element={<Layout />}>
                  <Route index element={<p>Обзор</p>} />
                  <Route path="connect" element={<p>Экран подключений</p>} />
                  <Route path="help" element={<Help />} />
                </Route>
              </Routes>
            )}
          </Ready>
          <ToastHost />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

/** Готовое сообщение видно только после неудачной отправки. */
const refused = () => ({ sendHelp: vi.fn().mockRejectedValue(new ApiRequestError("help_unavailable", 503)) });
async function readyMessage(note = "вопрос") {
  await userEvent.type(await screen.findByLabelText("Что не получается"), note);
  await userEvent.click(screen.getByRole("button", { name: "Отправить" }));
  return (await screen.findByLabelText("Готовое сообщение для письма")) as HTMLTextAreaElement;
}

it("счетчик ведет «Настройка сайта»: «Дальше» помощи зовет к ее карточке, а не к выбору счетчика (Issue #1206)", async () => {
  const setup = { site: base.site!.url, status: "active", held: false, yandex: true, steps: {}, values: {}, needs: [{ code: "check_account" }], consent: { actions: ["counter_create"], source: "owner" } };
  show({ ...base, connections: [{ provider: "yandex", status: "connected", scopes: ["metrika:write"], updated_at: null, delegated: true }] }, "/help/metrika", "help", { getSiteSetup: vi.fn().mockResolvedValue(setup) });
  await waitFor(() => expect(document.querySelector('a[href="/connect#site-setup"]')).toBeTruthy());
});

describe("Страница «Помощь»", () => {
  it("по шагу Метрики показывает что сделать, зачем, куда нажать, ошибки и ссылки", async () => {
    show(base, "/help?from=%2Fconnect%3Fstep%3Dmetrika%26guided%3D1");
    expect(await screen.findByRole("heading", { name: "Яндекс Метрика" })).toBeTruthy();
    for (const h of ["Что нужно сделать", "Зачем это нужно", "Куда нажать", "Какие доступы нужны", "Если не получилось", "Что дальше"]) {
      expect(screen.getByRole("heading", { name: h })).toBeTruthy();
    }
    // ошибки раскрываются по нажатию и ведут на инструкцию
    await userEvent.click(screen.getByText("Счетчик на сайте найден, но в вашем списке его нет"));
    expect(screen.getByRole("link", { name: "Счетчик на чужом аккаунте" }).getAttribute("href")).toBe("/guides/foreign-account");
    // прямая ссылка на сервис открывается в новой вкладке без передачи opener
    const ext = screen.getByRole("link", { name: /Открыть Яндекс Метрику/ });
    expect(ext.getAttribute("href")).toBe("https://metrika.yandex.ru/list");
    expect(ext.getAttribute("target")).toBe("_blank");
    expect(ext.getAttribute("rel")).toContain("noopener");
    expect(screen.getByRole("link", { name: "Открыть шаг «Метрика»" }).getAttribute("href")).toBe("/connect?step=metrika&guided=1");
    expect(screen.getByRole("link", { name: "Вернуться" }).getAttribute("href")).toBe("/connect?step=metrika&guided=1");
  });

  it("без адреса «откуда» открывает «С чего начать», а чужой адрес не принимает", async () => {
    show(base, "/help?from=%2F%2Fevil.example");
    expect(await screen.findByRole("heading", { name: "С чего начать" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "На обзор" }).getAttribute("href")).toBe("/");
  });

  it("если доступ к Яндексу отозван, говорит об этом в начале подсказки", async () => {
    const ya: Connection = { provider: "yandex", status: "revoked", scopes: [], updated_at: null };
    show({ ...base, connections: [ya] }, "/help?topic=metrika");
    const label = await screen.findByText(/Сейчас у вас:/);
    expect(label.parentElement?.textContent).toMatch(/Яндекс Метрика: нужно действие \(Доступ к Яндексу отозван/);
  });

  it("Тильда на шаге «Доступ»: помощь про блог, без «ограниченного доступа» и строки «Доступ к сайту» (Issue #567)", async () => {
    show(base, "/help?from=%2Fconnect%3Fstep%3Daccess", "help", refused());
    await screen.findByRole("heading", { name: "Блог на адресе вашего сайта" });
    expect(screen.queryByText(/Дайте нам ограниченный доступ/)).toBeNull();
    expect(screen.queryByRole("heading", { name: "Подключение блога WordPress" })).toBeNull();
    const msg = await readyMessage();
    expect(msg.value).toContain("Где я: Блог на адресе вашего сайта");
    expect(screen.getByRole("link", { name: /Открыть «Подключение блога»/ }).getAttribute("href")).toBe("/connect?step=access&guided=1");
  });

  it("обращение уходит из кабинета с шагом, в ответ номер и куда ответим", async () => {
    const sendHelp = vi.fn().mockResolvedValue({ number: 42 });
    show({ ...base, user: { ...base.user, email: "ivan@example.com" } }, "/help?from=%2Fconnect%3Fstep%3Dmetrika", "help", { sendHelp });
    await userEvent.type(await screen.findByLabelText("Что не получается"), "Нет счетчика");
    expect(screen.queryByLabelText("Готовое сообщение для письма")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Отправить" }));
    expect((await screen.findByRole("status")).textContent).toContain("Обращение № 42 получено. Ответим в течение рабочего дня на ivan@example.com.");
    expect(sendHelp).toHaveBeenCalledExactlyOnceWith({ step: "metrika", code: null, note: "Нет счетчика" });
  });

  it("не отправилось: текст остается, готовое сообщение копируется и есть почта", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    show({ ...base, site: { ...base.site!, engine: "wordpress" as const } }, "/help?from=%2Fconnect%3Fstep%3Daccess", "help", refused());
    await screen.findByRole("heading", { name: "Подключение блога WordPress" });
    const msg = await readyMessage("Не открывается инструкция");
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    expect(screen.getByRole("alert").textContent).toContain(SUPPORT_EMAIL);
    expect(screen.getByRole("link", { name: /Написать на/ }).getAttribute("href")).toBe(`mailto:${SUPPORT_EMAIL}`);
    expect((screen.getByLabelText("Что не получается") as HTMLTextAreaElement).value).toBe("Не открывается инструкция");
    expect(msg.readOnly).toBe(true);
    for (const part of ["Сайт: https://ventprom.example", "Движок: WordPress", "Где я: Подключение блога WordPress (/connect?step=access)", "Что не получается: Не открывается инструкция"]) expect(msg.value).toContain(part);
    await userEvent.click(screen.getByRole("button", { name: "Скопировать сообщение" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledExactlyOnceWith(msg.value));
    expect(msg.value).not.toContain('"c1"');
  });

  it("если браузер не дал скопировать, говорит честно", async () => {
    show(base, "/help?topic=site", "help", refused());
    await readyMessage();
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText: vi.fn().mockRejectedValue(new Error("denied")) } });
    await userEvent.click(screen.getByRole("button", { name: "Скопировать сообщение" }));
    expect(await screen.findByText(/Не удалось скопировать/)).toBeTruthy();
  });

  it("чужой кабинет на просмотр: писать от имени клиента нельзя", async () => {
    show({ ...base, view_only: true }, "/help?topic=google");
    expect(await screen.findByText(/отправить обращение может только клиент/)).toBeTruthy();
    expect(screen.queryByLabelText("Что не получается")).toBeNull();
  });

  it("список других подсказок не включает текущую и сохраняет откуда пришли", async () => {
    show(base, "/help?from=%2Fbrief");
    await screen.findByRole("heading", { name: "Анкета «О компании»" });
    const all = within(screen.getByRole("region", { name: "Другие подсказки" }));
    expect(all.queryByRole("link", { name: "Анкета «О компании»" })).toBeNull();
    expect(all.getByRole("link", { name: "Яндекс Метрика" }).getAttribute("href")).toBe("/help?topic=metrika&from=%2Fbrief");
  });
});

describe("Поле пояснения", () => {
  it("длина ограничена 2000 знаков, как на сервере", async () => {
    show(base, "/help?topic=site");
    const note = (await screen.findByLabelText("Что не получается")) as HTMLTextAreaElement;
    expect(note.maxLength).toBe(2000);
  });
  it("тема блога ведет на шаг «Как будут выходить статьи», где карточка блога (Issue #567)", async () => {
    show(base, "/help?topic=blog");
    await screen.findByRole("heading", { name: "Блог на адресе вашего сайта" });
    expect(screen.getByRole("link", { name: /Открыть «Подключение блога»/ }).getAttribute("href")).toBe("/connect?step=access&guided=1");
    expect(screen.queryByText(/Открыть настройки блога/)).toBeNull();
  });
});

describe("Состояние доступа к сайту и блога в помощи", () => {
  const wp = { ...base, site: { ...base.site!, engine: "wordpress" as const } };
  it("доступ WordPress «нужно действие» попадает в «Сейчас у вас» и в сообщение, «Загружаем» не остается", async () => {
    show(wp, "/help?topic=access", "help", { getWordPressAccess: vi.fn().mockResolvedValue({ status: "action_required" }), ...refused() });
    const label = await screen.findByText(/Сейчас у вас:/);
    expect(label.parentElement?.textContent).toMatch(/Подключение блога: нужно действие/);
    const msg = await readyMessage();
    expect(msg.value).toContain("Подключение блога: Нужно действие");
    expect(msg.value).not.toContain("Загружаем");
    expect(msg.value).toMatch(/Время: \d{4}-\d{2}-\d{2}T/);
  });
  it("не удалось получить состояние: «нет данных», а не «загружаем» и не «не подключено»", async () => {
    show(wp, "/help?topic=access", "help", { getWordPressAccess: vi.fn().mockRejectedValue(new Error("x")), ...refused() });
    const msg = await readyMessage();
    await waitFor(() => expect(msg.value).toContain("Подключение блога: Нет данных"));
    expect(msg.value).not.toContain("Загружаем");
  });
  it("блог у сайта не на WordPress: состояние берется у сервера", async () => {
    show(base, "/help?topic=blog", "help", { getBlog: vi.fn().mockResolvedValue({ configured: true, enabled: true, state: "ready", host: "blog.ventprom.example" }), ...refused() });
    const msg = await readyMessage();
    await waitFor(() => expect(msg.value).toContain("Блог на поддомене: Подключено"));
    expect(msg.value).not.toContain("Загружаем");
  });
});

describe("Кнопка «Нужна помощь» в шапке", () => {
  it("видна на экранах кабинета и ведет на помощь с запоминанием страницы", async () => {
    show(base, "/connect?step=google", "layout");
    const link = await screen.findByRole("link", { name: "Нужна помощь" });
    expect(link.getAttribute("href")).toBe("/help?from=%2Fconnect%3Fstep%3Dgoogle");
    await userEvent.click(link);
    expect(await screen.findByRole("heading", { name: "Google Search Console" })).toBeTruthy();
    expect(screen.getByTestId("where").textContent).toBe("/help?from=%2Fconnect%3Fstep%3Dgoogle");
    // на самой странице помощи кнопка не вкладывает адрес в адрес
    expect(screen.getByRole("link", { name: "Нужна помощь" }).getAttribute("href")).toBe("/help");
  });
});

describe("Помощь: темы команды", () => {
  it("тему про правки сайта в списке видит команда, клиент только по прямой ссылке с экрана правок", async () => {
    const title = TOPICS.find((t) => t.id === "sitework")!.title;
    show(base, "/help");
    await screen.findByTestId("where");
    expect(document.body.textContent).not.toContain(title);
    document.body.innerHTML = "";
    show(base, "/help?from=%2Fedit");
    await waitFor(() => expect(document.body.textContent).toContain(title));
    document.body.innerHTML = "";
    show({ ...base, platform_role: "admin" }, "/help");
    await waitFor(() => expect(document.body.textContent).toContain(title));
  });
});
