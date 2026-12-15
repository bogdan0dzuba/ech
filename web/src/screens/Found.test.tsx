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
import { Found } from "./Found";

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
      [{ status: "subdomain_found", url: null, via: "subdomain" }, "Найдено", /blog\.a\.ru уже существует/],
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

  it("нет провайдера: вопрос «Где вы покупали домен?» и нет кнопки инструкции", () => {
    render(<Found probe={probe({ domain: domain("unknown") })} />);
    expect(screen.getByText(/Не определили, у кого настроен ваш домен/)).toBeTruthy();
    expect(screen.getByText(/Где вы покупали домен\?/)).toBeTruthy();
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

  it("Selectel legacy: предупреждение и в строке, и в инструкции; обычных шагов нет", async () => {
    render(<Found probe={probe({ domain: domain("selectel", { legacy: true }) })} />);
    expect(within(rowOf("Домен")).getByRole("note").textContent).toBe("Старые серверы Selectel отключены с 01.12.2026, проверьте, у кого сейчас домен.");
    await userEvent.click(screen.getByRole("button", { name: "Показать, как добавить запись у вашего провайдера" }));
    expect(screen.queryByText(/Доменные зоны/)).toBeNull();
    expect(screen.getAllByText(/Старые серверы Selectel отключены/).length).toBeGreaterThanOrEqual(2);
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
    await userEvent.click(screen.getByRole("button", { name: /как добавить запись/ }));
    expect(screen.getByText(/Не подтверждено/)).toBeTruthy();
    expect(document.querySelector("ol")).toBeNull();
    unmount();
    render(<Found probe={probe({ domain: domain("nic_ru") })} />);
    await userEvent.click(screen.getByRole("button", { name: /как добавить запись/ }));
    expect(screen.getByText(/Путь не подтвержден/)).toBeTruthy();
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
  it("проба не удалась: карточки нет (остается прежнее сообщение)", async () => {
    await open(probe({ status: "no_data", reason: "Сайт не отвечает", engine: null }));
    await screen.findByText(/Сайт проверить не удалось/);
    expect(screen.queryByRole("heading", { name: "Что мы нашли" })).toBeNull();
  });
});

describe("BlogCard: инструкция под провайдера вместо общего текста", () => {
  const view: BlogView = {
    configured: true, state: "unverified", site_url: "https://a.ru", suggested_host: "blog.a.ru", enabled: true, host: "blog.a.ru", description: "", metrika_id: null, indexable: true,
    records: { a: { type: "A", name: "blog.a.ru", value: "159.194.252.11" }, txt: { type: "TXT", name: "_echo-blog.blog.a.ru", value: "echo-blog-verify=" + "0".repeat(32) } },
    ownership: { verified: false, verified_at: null }, dns: { status: null, problems: [], checked_at: null }, issues: [],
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
  const generic = /Откройте управление вашим доменом/;

  it("Beget: шаги провайдера, общего текста нет, кнопки «Копировать» у имени и значения", async () => {
    await open(probe({ domain: domain("beget") }));
    expect(await screen.findByText(/раздел «DNS»/)).toBeTruthy();
    expect(screen.queryByText(generic)).toBeNull();
    expect(screen.getByRole("heading", { name: "Блог на вашем поддомене" })).toBeTruthy();
    const write = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText: write }, configurable: true });
    fireEvent.click(screen.getAllByRole("button", { name: "Копировать значение записи" })[0]);
    await waitFor(() => expect(write).toHaveBeenCalledWith("159.194.252.11"));
    fireEvent.click(screen.getAllByRole("button", { name: "Копировать имя записи" })[1]);
    await waitFor(() => expect(write).toHaveBeenCalledWith("_echo-blog.blog.a.ru"));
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
    expect(await screen.findByText(/Старые серверы Selectel отключены с 01\.12\.2026/)).toBeTruthy();
    expect(screen.queryByText(/Доменные зоны/)).toBeNull();
  });
  it("Timeweb: выбор хостинг или облако", async () => {
    await open(probe({ domain: domain("timeweb") }));
    expect(await screen.findByRole("radio", { name: "Хостинг Timeweb" })).toBeTruthy();
    expect(screen.queryByText(generic)).toBeNull();
  });
});
