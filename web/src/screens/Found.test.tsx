// Карточка «Что мы нашли» и инструкция под провайдера (Issue #496, #498): экран, вставка в Connect и в BlogCard.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, BlogView, Me, ProbeBlog, ProbeDomain, SiteProbe } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { BlogCard } from "./BlogCard";
import Connect from "./Connect";
import { ToastHost } from "../ui/kit";
import { developerMessage, Found, supportCase, SupportNextStep } from "./Found";

const domain = (provider: ProbeDomain["provider"], extra: Partial<ProbeDomain> = {}): ProbeDomain => ({
  provider, ns: [], zone: "a.ru", legacy: false, reason: null, domain_connect: { status: "not_found", value: null }, ...extra,
});
const probe = (over: Partial<SiteProbe> = {}): SiteProbe => ({
  url: "https://a.ru", checked_at: "2026-12-15T10:00:00Z", status: "ok", reason: null, engine: "tilda",
  counters: { status: "found", ids: ["12345678"] }, ga4: { status: "not_in_html", ids: [] }, verification: { google: false, yandex: false },
  domain: domain("beget"), blog: { status: "none", url: null, via: null }, ...over,
});
const rowOf = (name: string) => screen.getByText(name).closest("li") as HTMLElement;

describe("Found: строки и статусы словами", () => {
  it("все шесть строк, у каждой метка статуса текстом", () => {
    render(<Found probe={probe()} />);
    expect(screen.getByRole("heading", { name: "Что мы нашли" })).toBeTruthy();
    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(6);
    expect(within(rowOf("Домен")).getByText("Найдено")).toBeTruthy();
    expect(within(rowOf("Блог")).getByText("Не нашли")).toBeTruthy();
    expect(within(rowOf("Счетчик Яндекс Метрики")).getByText("Найдено")).toBeTruthy();
    expect(within(rowOf("Тег Google")).getByText("Не нашли")).toBeTruthy();
  });

  it("блог: найден, на поддомене, нет, не удалось проверить", () => {
    const cases: [ProbeBlog, string, RegExp][] = [
      [{ status: "found", url: "https://a.ru/blog/", via: "link" }, "Найдено", /https:\/\/a\.ru\/blog\//],
      [{ status: "subdomain_found", url: null, via: "subdomain" }, "Адрес существует", /blog\.a\.ru существует, сайт по нему не проверяли/],
      [{ status: "none", url: null, via: null }, "Не нашли", /не нашли/],
      [{ status: "no_data", url: null, via: null }, "Не удалось проверить", /Это не значит, что блога нет/],
    ];
    for (const [blog, label, text] of cases) {
      const { unmount } = render(<Found probe={probe({ blog })} />);
      const r = rowOf("Блог");
      expect(within(r).getByText(label)).toBeTruthy();
      expect(within(r).getByText(text)).toBeTruthy();
      unmount();
    }
  });

  it("«не удалось проверить» не подменяется «не нашли»", () => {
    render(<Found probe={probe({ blog: { status: "no_data", url: null, via: null }, domain: domain("no_data", { zone: null, reason: "dns_unavailable" }) })} />);
    expect(within(rowOf("Блог")).queryByText("Не нашли")).toBeNull();
    expect(within(rowOf("Домен")).getByText("Не удалось проверить")).toBeTruthy();
    expect(within(rowOf("Домен")).queryByText("Не нашли")).toBeNull();
  });

  it("старая проба без domain и blog: «Не проверялось», не «нет»", () => {
    render(<Found probe={probe({ domain: undefined, blog: undefined })} />);
    expect(within(rowOf("Домен")).getByText("Не проверялось")).toBeTruthy();
    expect(within(rowOf("Блог")).getByText("Не проверялось")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /как добавить запись/ })).toBeNull();
  });

  it("нет провайдера: вопрос «Кто управляет настройками домена?», не отправляем к месту покупки, нет кнопки инструкции", () => {
    render(<Found probe={probe({ domain: domain("unknown") })} />);
    expect(screen.getByText(/Не определили, у кого настроен ваш домен/)).toBeTruthy();
    expect(screen.getByText(/Кто управляет настройками домена\?/)).toBeTruthy();
    expect(screen.getAllByText(/не тот, у кого домен куплен/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Где вы покупали/)).toBeNull();
    expect(screen.queryByRole("button", { name: /как добавить запись/ })).toBeNull();
  });

  it("no_data домена: без инструкции", () => {
    render(<Found probe={probe({ domain: domain("no_data", { zone: null, reason: "dns_unavailable" }) })} />);
    expect(screen.getByText(/Не удалось проверить, у кого настроен ваш домен/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /как добавить запись/ })).toBeNull();
  });

  it("сайт на адресе платформы: своего домена нет, инструкции нет", () => {
    render(<Found probe={probe({ url: "https://client.tilda.ws", domain: domain("cloudflare", { zone: "tilda.ws" }) })} />);
    expect(screen.getByText(/Сайт открывается на адресе платформы \(tilda\.ws\), своего домена нет/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /как добавить запись/ })).toBeNull();
    expect(screen.queryByText(/Cloudflare/)).toBeNull();
  });

  it("Selectel legacy: не «Найдено», предупреждение в строке, кнопки и шагов нет", () => {
    render(<Found probe={probe({ domain: domain("selectel", { legacy: true }) })} />);
    const r = rowOf("Домен");
    expect(within(r).getByRole("note").textContent).toBe("По документации Selectel старые серверы должны были прекратить работу с 01.12.2026, проверьте, у кого сейчас домен.");
    expect(within(r).queryByText("Найдено")).toBeNull();
    expect(within(r).getByText("Не удалось проверить")).toBeTruthy();
    expect(within(r).queryByText(/там добавляется запись/)).toBeNull();
    expect(screen.queryByRole("button", { name: /Показать/ })).toBeNull();
    expect(screen.queryByText(/Доменные зоны/)).toBeNull();
  });

  it("провайдер без подтвержденных шагов: кнопка «Показать справку провайдера», не «как добавить запись»", async () => {
    for (const id of ["regru_hosting", "nic_ru"] as const) {
      const { unmount } = render(<Found probe={probe({ domain: domain(id) })} />);
      expect(screen.queryByRole("button", { name: /как добавить запись/ })).toBeNull();
      await userEvent.click(screen.getByRole("button", { name: "Показать справку провайдера" }));
      expect(screen.getAllByText(/Не подтверждено/)).toHaveLength(1);
      expect(screen.getAllByRole("link").length).toBeGreaterThan(0);
      expect(screen.queryByText(/Шаги составлены/)).toBeNull();
      unmount();
    }
  });

  it("обзорный режим: в шагах нет слов про таблицу и возврат в кабинет, есть пояснение про шаг блога", async () => {
    for (const id of ["beget", "timeweb", "regru", "selectel", "yandex360", "cloudflare"] as const) {
      const { container, unmount } = render(<Found probe={probe({ domain: domain(id) })} />);
      await userEvent.click(screen.getByRole("button", { name: /как добавить запись/ }));
      if (id === "timeweb") await userEvent.click(screen.getByRole("radio", { name: "Хостинг Timeweb" }));
      const guide = container.querySelector("#found-guide") as HTMLElement;
      expect(guide.textContent).not.toMatch(/таблиц|вернитесь|вернуться/i);
      expect(guide.textContent).toContain("кабинет Echo AI покажет");
      expect(guide.querySelectorAll("ol li").length).toBeGreaterThanOrEqual(3);
      unmount();
    }
  });

  it("фраза «Шаги составлены по справке» есть, когда шаги есть", async () => {
    render(<Found probe={probe({ domain: domain("beget") })} />);
    await userEvent.click(screen.getByRole("button", { name: /как добавить запись/ }));
    expect(screen.getByText(/Шаги составлены по справке провайдера/)).toBeTruthy();
    expect(screen.queryByText(/Добавьте две записи/)).toBeNull();
  });

  it("контейнер инструкции всегда в DOM и скрыт, пока закрыт; aria-controls указывает на него", async () => {
    const { container } = render(<Found probe={probe()} />);
    const guide = container.querySelector("#found-guide") as HTMLElement;
    expect(guide.hidden).toBe(true);
    expect(screen.getByRole("button", { name: /как добавить запись/ }).getAttribute("aria-controls")).toBe("found-guide");
    await userEvent.click(screen.getByRole("button", { name: /как добавить запись/ }));
    expect(guide.hidden).toBe(false);
  });

  it("счетчик найден без номера: «Не удалось проверить», не «Не нашли»", () => {
    render(<Found probe={probe({ counters: { status: "found", ids: [] } })} />);
    const r = rowOf("Счетчик Яндекс Метрики");
    expect(within(r).getByText("Не удалось проверить")).toBeTruthy();
    expect(within(r).queryByText("Не нашли")).toBeNull();
  });
});

describe("Found: инструкция провайдера раскрывается по кнопке", () => {
  const steps: Record<string, RegExp> = {
    beget: /раздел «DNS»/,
    regru: /«Управление зоной»/,
    selectel: /«Доменные зоны»/,
    yandex360: /«Управлять DNS-записями»/,
    cloudflare: /только DNS/,
  };
  for (const [id, re] of Object.entries(steps)) {
    it(`${id}: шаги видны после нажатия, справка текстом, пароли не просим`, async () => {
      render(<Found probe={probe({ domain: domain(id as ProbeDomain["provider"]) })} />);
      expect(screen.queryByText(re)).toBeNull();
      const btn = screen.getByRole("button", { name: "Показать, как добавить запись у вашего провайдера" });
      expect(btn.getAttribute("aria-expanded")).toBe("false");
      await userEvent.click(btn);
      expect(screen.getByText(re)).toBeTruthy();
      expect(screen.getByText(/Пароль от кабинета провайдера нам не нужен/)).toBeTruthy();
      expect(screen.getByText(/сверено 15\.12\.2026/)).toBeTruthy();
      const link = screen.getAllByRole("link")[0] as HTMLAnchorElement;
      expect(link.textContent).toBe(link.getAttribute("href"));
      expect(link.getAttribute("rel")).toContain("noopener");
      expect(screen.getByRole("button", { name: "Скрыть инструкцию провайдера" })).toBeTruthy();
    });
  }

  it("Timeweb: сначала выбор «хостинг или облако», шагов до выбора нет", async () => {
    render(<Found probe={probe({ domain: domain("timeweb") })} />);
    await userEvent.click(screen.getByRole("button", { name: /как добавить запись/ }));
    expect(screen.getByText(/хостинг и облако не отличить/)).toBeTruthy();
    expect(screen.queryByText(/Редактор DNS/)).toBeNull();
    await userEvent.click(screen.getByRole("radio", { name: "Хостинг Timeweb" }));
    expect(screen.getByText(/«Редактор DNS»/)).toBeTruthy();
    await userEvent.click(screen.getByRole("radio", { name: "Облако Timeweb Cloud" }));
    expect(screen.queryByText(/«Редактор DNS»/)).toBeNull();
    expect(screen.getByText(/Откройте раздел «DNS»/)).toBeTruthy();
  });

  it("REG.RU хостинг и RU-CENTER: помечено «не подтверждено», без выдуманных шагов", async () => {
    const { unmount } = render(<Found probe={probe({ domain: domain("regru_hosting") })} />);
    await userEvent.click(screen.getByRole("button", { name: "Показать справку провайдера" }));
    expect(screen.getByText(/Не подтверждено/)).toBeTruthy();
    expect(document.querySelector("ol")).toBeNull();
    unmount();
    render(<Found probe={probe({ domain: domain("nic_ru") })} />);
    await userEvent.click(screen.getByRole("button", { name: "Показать справку провайдера" }));
    expect(screen.getAllByText(/Не подтверждено/)).toHaveLength(1);
    expect(screen.getByText(/Если у вас VDS-хостинг/)).toBeTruthy();
  });

  it("зона чужая: кнопки инструкции нет", () => {
    render(<Found probe={probe({ url: "https://other.ru", domain: domain("beget") })} />);
    expect(screen.queryByRole("button", { name: /как добавить запись/ })).toBeNull();
  });
});

const me = (): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "i", email: null, yandex_linked: true },
  client: { id: "c", name: "А", slug: "a" }, platform_role: "client", membership_role: "owner", admin_sections: [],
  connections: [], site: { url: "https://a.ru", engine: "tilda", metrika_counter_id: null, webmaster_host_id: null },
});

function Ready({ children }: { children: React.ReactNode }) {
  const { state } = useSession();
  return state.status === "ready" ? <>{children}</> : null;
}

describe("Connect: «Что мы нашли» после пробы, перед выбором движка", () => {
  async function open(p: SiteProbe | null) {
    const api = { me: vi.fn().mockResolvedValue(me()), getProbe: vi.fn().mockResolvedValue(p), probeSite: vi.fn() };
    render(
      <ApiProvider api={api as unknown as Api}>
        <SessionProvider>
          <MemoryRouter initialEntries={["/connect?step=site"]}>
            <Ready><Connect /></Ready>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
  }
  it("карточка есть и стоит перед выбором движка", async () => {
    await open(probe({ engine: "unknown" }));
    const card = await screen.findByRole("heading", { name: "Что мы нашли" });
    const legend = await screen.findByText("На чем сделан сайт", { selector: "legend" });
    expect(card.compareDocumentPosition(legend) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
  it("сайт не открылся, но домен или блог из пробы есть: карточка с честными строками", async () => {
    await open(probe({ status: "no_data", reason: "Сайт не отвечает", engine: null, counters: { status: "no_data", ids: [] }, ga4: undefined, verification: undefined }));
    await screen.findByText(/Сайт проверить не удалось/);
    expect(await screen.findByRole("heading", { name: "Что мы нашли" })).toBeTruthy();
    expect(within(rowOf("Домен")).getByText("Найдено")).toBeTruthy();
    expect(within(document.querySelector('[data-row="engine"]') as HTMLElement).getByText("Не удалось проверить")).toBeTruthy();
    expect(within(rowOf("Счетчик Яндекс Метрики")).getByText("Не удалось проверить")).toBeTruthy();
    expect(within(rowOf("Тег Google")).getByText("Не проверялось")).toBeTruthy();
  });
  it("сайт не открылся и полей domain и blog нет: карточки нет (остается прежнее сообщение)", async () => {
    await open(probe({ status: "no_data", reason: "Сайт не отвечает", engine: null, domain: undefined, blog: undefined }));
    await screen.findByText(/Сайт проверить не удалось/);
    expect(screen.queryByRole("heading", { name: "Что мы нашли" })).toBeNull();
  });
});

describe("BlogCard: инструкция под провайдера вместо общего текста", () => {
  const view: BlogView = {
    configured: true, state: "unverified", site_url: "https://a.ru", suggested_host: "blog.a.ru", enabled: true, host: "blog.a.ru", description: "", metrika_id: null, indexable: true,
    records: { a: { type: "A", name: "blog.a.ru", value: "159.194.252.11" }, txt: { type: "TXT", name: "_echo-blog.blog.a.ru", value: "echo-blog-verify=" + "0".repeat(32) } },
    primary_records: "a_txt", ownership: { verified: false, verified_at: null, method: null }, dns: { status: null, problems: [], checked_at: null }, issues: [],
  };
  async function open(p: SiteProbe | null | "fail" | "absent") {
    const api: Record<string, unknown> = { me: vi.fn().mockResolvedValue(me()), getBlog: vi.fn().mockResolvedValue(view) };
    if (p === "fail") api.getProbe = vi.fn().mockRejectedValue(new Error("нет"));
    else if (p !== "absent") api.getProbe = vi.fn().mockResolvedValue(p);
    render(
      <ApiProvider api={api as unknown as Api}>
        <SessionProvider>
          <MemoryRouter>
            <Ready><BlogCard /></Ready>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    await screen.findByText("159.194.252.11");
  }
  const generic = /Найдите записи домена/;

  it("Beget: шаги провайдера, общего текста нет, кнопки «Копировать» у имени и значения", async () => {
    await open(probe({ domain: domain("beget") }));
    expect(await screen.findByText(/раздел «DNS»/)).toBeTruthy();
    expect(screen.queryByText(generic)).toBeNull();
    expect(screen.getByRole("heading", { name: "Блог на вашем поддомене" })).toBeTruthy();
    const write = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText: write }, configurable: true });
    fireEvent.click(screen.getByRole("button", { name: "Копировать значение записи A" }));
    await waitFor(() => expect(write).toHaveBeenCalledWith("159.194.252.11"));
    fireEvent.click(screen.getByRole("button", { name: "Копировать имя записи TXT" }));
    await waitFor(() => expect(write).toHaveBeenCalledWith("_echo-blog.blog"));
    fireEvent.click(screen.getByRole("button", { name: "Копировать полное имя записи TXT" }));
    await waitFor(() => expect(write).toHaveBeenCalledWith("_echo-blog.blog.a.ru"));
  });

  it("полный режим: шаги отсылают к шагу 2 с записями", async () => {
    await open(probe({ domain: domain("beget") }));
    expect(await screen.findByText(/Значения берите из шага 2 ниже/)).toBeTruthy();
    expect(screen.queryByText(/покажет кабинет Echo AI на шаге блога/)).toBeNull();
  });

  it("сайт на адресе платформы: баннер, без таблицы записей, без «Что сделать» и без «Подключить блог»", async () => {
    const platformView: BlogView = { ...view, configured: false, state: "not_configured", enabled: false, host: null, records: null, site_url: "https://client.tilda.ws", suggested_host: "blog.client.tilda.ws" };
    const api = { me: vi.fn().mockResolvedValue(me()), getBlog: vi.fn().mockResolvedValue(platformView), getProbe: vi.fn().mockResolvedValue(probe({ url: "https://client.tilda.ws", domain: domain("cloudflare", { zone: "tilda.ws" }) })) };
    render(
      <ApiProvider api={api as unknown as Api}>
        <SessionProvider>
          <MemoryRouter>
            <Ready><BlogCard /></Ready>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    expect(await screen.findByText(/Сайт открывается на адресе платформы, своего домена нет/)).toBeTruthy();
    expect(screen.queryByText(/Что сделать/)).toBeNull();
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByRole("button", { name: "Подключить блог" })).toBeNull();
    expect(screen.queryByText(generic)).toBeNull();
  });

  it("платформа и блог уже подключен: таблицы и шагов нет, «Выключить блог» остается", async () => {
    const api = { me: vi.fn().mockResolvedValue(me()), getBlog: vi.fn().mockResolvedValue({ ...view, site_url: "https://client.tilda.ws" }), getProbe: vi.fn().mockResolvedValue(probe({ url: "https://client.tilda.ws", domain: domain("cloudflare", { zone: "tilda.ws" }) })) };
    render(
      <ApiProvider api={api as unknown as Api}>
        <SessionProvider>
          <MemoryRouter>
            <Ready><BlogCard /></Ready>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    expect(await screen.findByText(/своего домена нет/)).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByText(/Что сделать/)).toBeNull();
    expect(screen.getByRole("button", { name: "Выключить блог" })).toBeTruthy();
  });

  it("полный режим: явно две записи с разными именами, шаги Beget повторяются для каждой записи из шага 2", async () => {
    await open(probe({ domain: domain("beget") }));
    expect(await screen.findByText("Нужны две записи (имена у них разные), значения берите из шага 2. Действия ниже повторите для каждой записи.")).toBeTruthy();
    expect(screen.getByText(/Повторите два предыдущих шага для каждой записи из шага 2 \(имена у них разные\)/)).toBeTruthy();
    expect(screen.getByText(/Для имени записи нужна своя подзона/)).toBeTruthy();
  });

  it("полный режим у Timeweb (хостинг): поддомен из имени записи и повтор для каждой записи", async () => {
    await open(probe({ domain: domain("timeweb") }));
    await userEvent.click(await screen.findByRole("radio", { name: "Хостинг Timeweb" }));
    expect(screen.getByText("Нужны две записи (имена у них разные), значения берите из шага 2. Действия ниже повторите для каждой записи.")).toBeTruthy();
    expect(screen.getByText(/выберите поддомен из имени записи/)).toBeTruthy();
    expect(screen.getByText(/Нажмите «Сохранить» и повторите для каждой записи из шага 2/)).toBeTruthy();
  });

  it("сайт на адресе платформы без пробы: баннер и нет формы, платформу видно по адресу сайта", async () => {
    const platformView: BlogView = { ...view, configured: false, state: "not_configured", enabled: false, host: null, records: null, site_url: "https://www.client.tilda.ws/", suggested_host: "blog.client.tilda.ws" };
    for (const getProbe of [vi.fn().mockResolvedValue(null), vi.fn().mockRejectedValue(new Error("нет")), undefined]) {
      const api: Record<string, unknown> = { me: vi.fn().mockResolvedValue(me()), getBlog: vi.fn().mockResolvedValue(platformView) };
      if (getProbe) api.getProbe = getProbe;
      const { unmount } = render(
        <ApiProvider api={api as unknown as Api}>
          <SessionProvider>
            <MemoryRouter>
              <Ready><BlogCard /></Ready>
            </MemoryRouter>
          </SessionProvider>
        </ApiProvider>,
      );
      expect(await screen.findByText(/Сайт открывается на адресе платформы, своего домена нет/)).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Подключить блог" })).toBeNull();
      expect(screen.queryByText(generic)).toBeNull();
      unmount();
    }
  });

  it("буфер обмена отказал: «Не удалось скопировать, выделите значение вручную»", async () => {
    const api = { me: vi.fn().mockResolvedValue(me()), getBlog: vi.fn().mockResolvedValue(view), getProbe: vi.fn().mockResolvedValue(null) };
    render(
      <ApiProvider api={api as unknown as Api}>
        <SessionProvider>
          <MemoryRouter>
            <ToastHost />
            <Ready><BlogCard /></Ready>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    await screen.findByText("159.194.252.11");
    Object.defineProperty(navigator, "clipboard", { value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) }, configurable: true });
    fireEvent.click(screen.getByRole("button", { name: "Копировать значение записи A" }));
    expect(await screen.findByText("Не удалось скопировать, выделите значение вручную")).toBeTruthy();
  });

  it("unknown и no_data: общий текст остается запасным, провайдера не называем", async () => {
    await open(probe({ domain: domain("unknown") }));
    expect(await screen.findByText(generic)).toBeTruthy();
    expect(screen.getByText(/Не определили, у кого настроен ваш домен/)).toBeTruthy();
  });
  it("no_data", async () => {
    await open(probe({ domain: domain("no_data", { zone: null, reason: "dns_unavailable" }) }));
    expect(await screen.findByText(generic)).toBeTruthy();
    expect(screen.getByText(/Не удалось проверить, у кого настроен ваш домен/)).toBeTruthy();
  });
  it("нет пробы, сбой пробы, метода getProbe нет: только общий текст", async () => {
    for (const p of [null, "fail", "absent"] as const) {
      await open(p);
      expect(await screen.findByText(generic)).toBeTruthy();
      expect(screen.queryByText(/раздел «DNS»/)).toBeNull();
      document.body.innerHTML = "";
    }
  });
  it("проба для другого сайта: инструкцию не показываем", async () => {
    await open(probe({ url: "https://other.ru", domain: domain("beget", { zone: "other.ru" }) }));
    expect(await screen.findByText(generic)).toBeTruthy();
    expect(screen.queryByText(/раздел «DNS»/)).toBeNull();
  });
  it("Selectel legacy: предупреждение вместо шагов", async () => {
    await open(probe({ domain: domain("selectel", { legacy: true }) }));
    expect(await screen.findByText(/По документации Selectel старые серверы должны были прекратить работу с 01\.12\.2026/)).toBeTruthy();
    expect(screen.queryByText(/Доменные зоны/)).toBeNull();
  });
  it("Timeweb: выбор хостинг или облако", async () => {
    await open(probe({ domain: domain("timeweb") }));
    expect(await screen.findByRole("radio", { name: "Хостинг Timeweb" })).toBeTruthy();
    expect(screen.queryByText(generic)).toBeNull();
  });
});

describe("Подсказки сопровождения", () => {
  it("показывает следующий шаг и копирует обращение только для домена пробы", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<Found probe={probe({ counters: { status: "not_in_html", ids: [] } })} />);
    expect(screen.getByRole("heading", { name: "Следующий шаг" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Скопировать обращение разработчику" }));
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining("a.ru"));
    expect(writeText.mock.calls[0][0]).toContain("Проверьте, подключены ли");
    expect(writeText.mock.calls[0][0]).toContain("Пароли и ключи передавать не нужно");
  });

  it("позволяет выбрать потерянный доступ, размещение, подрядчика и платформу", async () => {
    render(<Found probe={probe()} />);
    await userEvent.click(screen.getByText("Текст обращения и другие случаи"));
    for (const [label, fragment] of [
      ["Нет доступа к сайту", "безопасный доступ"],
      ["Не знаем, где расположен сайт", "где размещен сайт"],
      ["Сайт вел старый подрядчик", "передать управление"],
      ["Неизвестна платформа", "на какой платформе"],
      ["Виден только один сервис", "Если они настроены"],
    ]) {
      await userEvent.selectOptions(screen.getByLabelText("Ситуация"), label);
      expect((screen.getByLabelText("Обращение разработчику") as HTMLTextAreaElement).value).toContain(fragment);
    }
  });

  it("учитывает выбранные ресурсы только совпадающего сайта и отзыв доступа", () => {
    const p = probe({ counters: { status: "not_in_html", ids: [] }, ga4: { status: "not_in_html", ids: [] } });
    const current = { ...me(), site: { ...me().site!, url: "https://a.ru", metrika_counter_id: "123", ga4_property_id: null, gsc_site_url: null }, connections: [] };
    expect(supportCase(p, current)).toBe("one");
    expect(supportCase(p, { ...current, site: { ...current.site, url: "https://other.ru" } })).toBe("analytics");
    expect(supportCase(p, { ...current, connections: [{ provider: "yandex", status: "revoked", scopes: [], updated_at: null }] })).toBe("access");
    expect(developerMessage("a.ru", "one")).not.toContain("other.ru");
  });

  it("открывает текст при отказе буфера обмена", async () => {
    Object.defineProperty(navigator, "clipboard", { value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) }, configurable: true });
    render(<Found probe={probe()} />);
    await userEvent.click(screen.getByRole("button", { name: "Скопировать обращение разработчику" }));
    expect(await screen.findByText("Скопируйте текст вручную.")).toBeTruthy();
    expect(screen.getByLabelText("Обращение разработчику")).toBeTruthy();
  });
});

it("скрывает помощь при работающем подключении и показывает ее при отзыве", async () => {
  const current: Me = { ...me(),
    connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }, { provider: "google", status: "connected", scopes: [], updated_at: null }],
    site: { ...me().site!, url: "https://a.ru", metrika_counter_id: "123", webmaster_host_id: "host", gsc_site_url: "https://a.ru", ga4_property_id: "456" } };
  const { rerender } = render(<SupportNextStep probe={probe()} me={current} />);
  const summary = screen.getByText("Нужна помощь с доступом?");
  expect(summary.closest("details")?.open).toBe(false);
  await userEvent.click(summary);
  expect(summary.closest("details")?.open).toBe(true);
  rerender(<SupportNextStep probe={probe()} me={{ ...current, connections: [{ ...current.connections[0], status: "revoked" }] }} />);
  expect(screen.queryByText("Нужна помощь с доступом?")).toBeNull();
  expect(screen.getByRole("heading", { name: "Следующий шаг" })).toBeTruthy();
});

it("показывает следующий шаг сразу, если подключен только один провайдер", () => {
  const current: Me = { ...me(), site: { ...me().site!, url: "https://a.ru", metrika_counter_id: "123", webmaster_host_id: "host", gsc_site_url: null, ga4_property_id: null },
    connections: [{ provider: "yandex", status: "connected", scopes: [], updated_at: null }] };
  render(<SupportNextStep probe={probe()} me={current} />);
  expect(screen.queryByText("Нужна помощь с доступом?")).toBeNull();
  expect(screen.getByRole("heading", { name: "Следующий шаг" })).toBeTruthy();
  expect(screen.getByText("Проверьте доступ к оставшемуся сервису, если клиент его использует.")).toBeTruthy();
});
