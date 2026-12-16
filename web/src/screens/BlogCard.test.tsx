import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeBlog } from "../api/client";
import { ApiRequestError, type Api, type BlogView, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { MemoryRouter } from "react-router-dom";
import { BlogCard } from "./BlogCard";

const none: BlogView = {
  configured: false, state: "not_configured", site_url: "https://a.ru", suggested_host: "blog.a.ru", enabled: false, host: null, description: "", metrika_id: null, indexable: true,
  records: null, primary_records: "a_txt", ownership: { verified: false, verified_at: null, method: null }, dns: { status: null, problems: [], checked_at: null }, issues: [],
};
const saved: BlogView = {
  ...none, configured: true, state: "unverified", enabled: true, host: "blog.a.ru", description: "О нас",
  records: { a: { type: "A", name: "blog.a.ru", value: "159.194.252.11" }, txt: { type: "TXT", name: "_echo-blog.blog.a.ru", value: "echo-blog-verify=" + "0".repeat(32) } },
};
const me = (role: "owner" | "member"): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "i", email: null, yandex_linked: true },
  client: { id: "c", name: "А", slug: "a" }, platform_role: "client", membership_role: role, admin_sections: [], connections: [], site: { url: "https://a.ru", engine: "tilda", metrika_counter_id: null, webmaster_host_id: null },
});

/** Записи шага 2 (без запасного варианта). */
const mainRecords = () => [...document.querySelectorAll("[data-record]")].filter((e) => !e.closest("[data-spare]")).map((e) => e.getAttribute("data-record"));

/**
 * Текст карточки, который видит человек без раскрытия: без блока специалиста, запасного варианта, полей записей (там значения
 * и названия полей панели как есть) и текста задания для ИИ. Название раздела панели в кавычках («DNS») допустимо.
 */
function plainText() {
  const card = document.querySelector("section")!.cloneNode(true) as HTMLElement;
  card.querySelectorAll("details, [data-record], [data-ai-task] pre").forEach((e) => e.remove());
  return (card.textContent ?? "").replace(/«DNS[^»]*»/g, "");
}

function Ready() {
  const { state } = useSession();
  return state.status === "ready" ? <BlogCard /> : null;
}

async function open(api: Partial<Api>, role: "owner" | "member" = "owner") {
  const full = { me: vi.fn().mockResolvedValue(me(role)), ...api };
  render(
    <ApiProvider api={full as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}

describe("Блог на поддомене", () => {
  it("не подключен: подсказка имени, сохранение показывает записи DNS", async () => {
    const save = vi.fn().mockResolvedValue(saved);
    await open({ getBlog: vi.fn().mockResolvedValue(none), saveBlog: save });
    const input = (await screen.findByLabelText("Имя поддомена")) as HTMLInputElement;
    await waitFor(() => expect(input.value).toBe("blog.a.ru"));
    fireEvent.click(screen.getByRole("button", { name: "Подключить блог" }));
    expect(await screen.findByText("159.194.252.11")).toBeTruthy();
    expect(screen.getByText("_echo-blog.blog.a.ru")).toBeTruthy();
    expect(screen.getByText("Ждет подтверждения домена")).toBeTruthy();
    expect(save).toHaveBeenCalledWith({ host: "blog.a.ru", description: "", metrika_id: null, indexable: true });
    expect(screen.getByText("Еще не проверяли")).toBeTruthy();
  });

  it("проверка DNS без данных: «нет данных», не «в порядке» и не «не найдено»", async () => {
    const check = vi.fn().mockResolvedValue({ ...saved, dns: { status: null, problems: [], checked_at: "2026-12-14T10:00:00+00:00" } });
    await open({ getBlog: vi.fn().mockResolvedValue(saved), checkBlog: check });
    fireEvent.click(await screen.findByText("Проверить запись"));
    expect((await screen.findAllByText(/Проверка не получила ответа/)).length).toBeGreaterThan(0);
    expect(screen.queryByText("найдена")).toBeNull();
    expect(screen.queryByText("не найдена")).toBeNull();
    expect(screen.queryByText(/Найдено:/)).toBeNull();
    // у каждой записи свое «нет данных»
    for (const key of ["a", "txt"]) expect(document.querySelector(`[data-record="${key}"]`)!.textContent).toContain("нет данных");
  });

  it("проблемы DNS словами, подтвержденный домен, ошибки запросов", async () => {
    const bad: BlogView = { ...saved, dns: { status: "problem", problems: ["aaaa_present", "caa_blocks", "zzz"], checked_at: "2026-12-14T10:00:00+00:00" } };
    const check = vi.fn().mockRejectedValueOnce(new ApiRequestError("rate_limited", 429)).mockResolvedValueOnce({ ...bad, state: "ready", ownership: { verified: true, verified_at: "2026-12-14T10:00:00+00:00" } });
    await open({ getBlog: vi.fn().mockResolvedValue(bad), checkBlog: check });
    expect(await screen.findByText(/для специалиста: запись AAAA/)).toBeTruthy();
    // замечание про лишнюю запись стоит у строки адреса, а не общим списком
    expect(document.querySelector('[data-record="a"]')!.textContent).toContain("мешает другая запись");
    expect(document.querySelector('[data-record="a"]')!.textContent).toContain("для специалиста: запись AAAA");
    expect(document.querySelector('[data-record="txt"]')!.textContent).toContain("не найдена");
    expect(screen.getByText(/не разрешает выпуск защищенного соединения/)).toBeTruthy();
    expect(screen.getByText(/код: zzz/)).toBeTruthy();
    expect(screen.getByText("Найдено: 0 из 2")).toBeTruthy();
    expect(document.querySelector("[data-trouble]")!.textContent).toContain("Если не получилось");
    fireEvent.click(screen.getByText("Проверить запись"));
    expect(await screen.findByText(/Проверку уже запускали/)).toBeTruthy();
    fireEvent.click(screen.getByText("Проверить запись"));
    expect(await screen.findByText("Домен подтвержден")).toBeTruthy();
    expect(screen.getByText(/выкладываем мы/)).toBeTruthy();
  });

  it("основной текст без технических слов: DNS, CAA, резолвер только в блоке «Подробнее для специалиста»", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue(saved) });
    expect(await screen.findByText("Откройте настройки домена")).toBeTruthy();
    expect(screen.getByText("Добавьте 2 записи")).toBeTruthy();
    expect(screen.getByText("Проверьте")).toBeTruthy();
    expect(plainText()).not.toMatch(/DNS|TXT|CAA|CNAME|AAAA|резолвер|регистратор/i);
  });

  it("ошибка имени понятным текстом, настройки не теряются", async () => {
    const save = vi.fn().mockRejectedValue(new ApiRequestError("host_taken", 409));
    await open({ getBlog: vi.fn().mockResolvedValue(saved), saveBlog: save });
    fireEvent.change(await screen.findByLabelText("Имя поддомена"), { target: { value: "news" } });
    fireEvent.click(screen.getByText("Сохранить"));
    expect(await screen.findByText(/уже подтвердил другой клиент/)).toBeTruthy();
    expect((screen.getByLabelText("Имя поддомена") as HTMLInputElement).value).toBe("news");
  });

  it("выключение требует подтверждения", async () => {
    const off = vi.fn().mockResolvedValue({ ...none, configured: true, state: "disabled", host: "blog.a.ru" });
    await open({ getBlog: vi.fn().mockResolvedValue(saved), disableBlog: off });
    fireEvent.click(await screen.findByText("Выключить блог"));
    expect(off).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Да, выключить"));
    expect(await screen.findByText("Выключен")).toBeTruthy();
    expect(off).toHaveBeenCalledOnce();
  });

  it("участник не владелец: настройки только читает", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue(saved) }, "member");
    expect(await screen.findByText(/меняет только владелец/)).toBeTruthy();
    expect(screen.queryByLabelText("Имя поддомена")).toBeNull();
    expect((screen.getByText("Проверить запись") as HTMLButtonElement).disabled).toBe(true);
  });

  it("нет ответа сервера: сообщение, а не пустая карточка", async () => {
    await open({ getBlog: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    expect(await screen.findByText(/Нет связи с сервером/)).toBeTruthy();
  });

  it("сайт не сохранен: подключать нечего", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue({ ...none, site_url: null, suggested_host: null }) });
    expect(await screen.findByText(/Сначала сохраните адрес сайта/)).toBeTruthy();
    expect(screen.queryByLabelText("Имя поддомена")).toBeNull();
  });
});

const TOKEN = "1".repeat(32);
const withCname: BlogView = {
  ...saved, primary_records: "cname",
  records: { cname: { type: "CNAME", name: "blog.a.ru", value: TOKEN + ".b.echo-ai.tech." }, ...saved.records! },
};

describe("Блог одной записью (решение 129)", () => {
  it("основной путь: в таблице одна запись, две записи только в блоке для специалиста", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue(withCname) });
    expect(await screen.findByText(TOKEN + ".b.echo-ai.tech.")).toBeTruthy();
    expect(screen.getByText("Добавьте одну запись")).toBeTruthy();
    expect(mainRecords()).toEqual(["cname"]);
    const spare = document.querySelector("[data-spare]")!;
    expect(spare.textContent).toContain("Вместо нее добавьте две записи ниже");
    expect([...spare.querySelectorAll("[data-record]")].map((e) => e.getAttribute("data-record"))).toEqual(["a", "txt"]);
    expect(plainText()).not.toMatch(/DNS|TXT|CAA|CNAME|AAAA|резолвер|регистратор/i);
  });

  it("запасной путь без флага: две записи, как раньше", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue(saved) });
    expect(await screen.findByText("159.194.252.11")).toBeTruthy();
    expect(screen.queryByText(TOKEN + ".b.echo-ai.tech.")).toBeNull();
    expect(mainRecords()).toEqual(["a", "txt"]);
    expect(screen.getByText("Добавьте 2 записи")).toBeTruthy();
    expect(document.querySelector("[data-spare]")).toBeNull();
  });

  it("подтвержденному блогу показывается то, чем он подтвержден", async () => {
    const own = (method: "txt" | "cname" | null) => ({ ...withCname, state: "ready" as const, ownership: { verified: true, verified_at: "2026-12-16T10:00:00+00:00", method } });
    for (const [method, rows] of [["cname", 1], ["txt", 2], [null, 2]] as const) {
      const { unmount } = render(
        <ApiProvider api={{ me: vi.fn().mockResolvedValue(me("owner")), getBlog: vi.fn().mockResolvedValue(own(method)) } as unknown as Api}>
          <SessionProvider>
            <MemoryRouter>
              <Ready />
            </MemoryRouter>
          </SessionProvider>
        </ApiProvider>,
      );
      await waitFor(() => expect(document.querySelector("[data-record]")).toBeTruthy());
      expect(mainRecords()).toHaveLength(rows);
      expect(document.querySelector("[data-ai-task]")).toBeNull(); // домен подтвержден: задание для ИИ не нужно
      unmount();
    }
  });

  it("основной путь выключили, а блог подтвержден записью cname: карточка не просит две записи", async () => {
    const off: BlogView = { ...withCname, state: "ready", primary_records: "a_txt", ownership: { verified: true, verified_at: "2026-12-16T10:00:00+00:00", method: "cname" } };
    await open({ getBlog: vi.fn().mockResolvedValue(off) });
    expect(await screen.findByText(TOKEN + ".b.echo-ai.tech.")).toBeTruthy();
    expect(mainRecords()).toEqual(["cname"]);
  });

  it("неполадки нашей стороны говорят «ничего менять не нужно»", async () => {
    const bad: BlogView = { ...withCname, dns: { status: "problem", problems: ["cname_target_missing", "cname_target_wrong", "target_caa_blocks"], checked_at: "2026-12-16T10:00:00+00:00" } };
    await open({ getBlog: vi.fn().mockResolvedValue(bad) });
    expect(await screen.findByText(/адрес еще не готов/)).toBeTruthy();
    expect(screen.getByText(/указывает на другой адрес/)).toBeTruthy();
    expect(screen.getByText(/не готов выпуск защищенного соединения/)).toBeTruthy();
    expect(screen.getAllByText(/Ничего менять не нужно/)).toHaveLength(3);
  });

  it("разбор ответа: основной путь только при записи cname, путь подтверждения только из известных", () => {
    expect(normalizeBlog(withCname).primary_records).toBe("cname");
    expect(normalizeBlog({ ...withCname, records: saved.records }).primary_records).toBe("a_txt"); // нет записи cname: нечего показывать
    expect(normalizeBlog({ ...withCname, primary_records: "weird" }).primary_records).toBe("a_txt");
    expect(normalizeBlog({ ...withCname, ownership: { verified: true, verified_at: null, method: "zzz" } }).ownership.method).toBeNull();
    expect(normalizeBlog(withCname).records?.cname?.value).toBe(TOKEN + ".b.echo-ai.tech.");
  });
});

describe("разбор ответа блога", () => {
  it("мусор не становится «в порядке»: неизвестные состояние и статус DNS", () => {
    const v = normalizeBlog({ ...saved, state: "weird", dns: { status: "fine", problems: ["a_wrong", 5], checked_at: 7 }, extra: 1 });
    expect(v.state).toBe("not_configured");
    expect(v.dns).toEqual({ status: null, problems: ["a_wrong"], checked_at: null });
    expect("extra" in v).toBe(false);
    expect(normalizeBlog({}).records).toBeNull();
    expect(() => normalizeBlog(null)).toThrow();
  });
});

const cfProbe = {
  url: "https://a.ru", checked_at: "2026-12-16T10:00:00Z", status: "ok", reason: null, engine: "tilda",
  counters: { status: "found", ids: [] }, ga4: { status: "not_in_html", ids: [] }, verification: { google: false, yandex: false },
  domain: { provider: "cloudflare", ns: [], zone: "a.ru", legacy: false, reason: null, domain_connect: { status: "not_found", value: null } },
  blog: { status: "none", url: null, via: null },
};

describe("инструкция для человека и задание для ИИ (Issue #669)", () => {
  it("поля как в панели: тип, короткое имя и полное, значение; у Cloudflare прокси выключить", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue(saved), getProbe: vi.fn().mockResolvedValue(cfProbe) });
    await waitFor(() => expect(document.querySelector("[data-provider='cloudflare']")).toBeTruthy());
    const a = document.querySelector('[data-record="a"]') as HTMLElement;
    expect(a.textContent).toContain("Тип");
    expect(a.querySelector(".dns-val .mono")!.textContent).toBe("blog");
    expect(a.textContent).toContain("сама дописывает «.a.ru»");
    expect(a.textContent).toContain("blog.a.ru");
    expect(a.textContent).toContain("Прокси");
    expect(a.textContent).toContain("«DNS only»");
    const txt = document.querySelector('[data-record="txt"]') as HTMLElement;
    expect(txt.querySelector(".dns-val .mono")!.textContent).toBe("_echo-blog.blog");
    expect(txt.textContent).not.toContain("Прокси"); // у текстовой записи прокси нет
    // каждое значение копируется отдельно: короткое имя, полное имя, значение
    expect(screen.getByRole("button", { name: "Копировать имя записи A" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Копировать полное имя записи A" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Копировать значение записи TXT" })).toBeTruthy();
  });

  it("без пробы провайдера: общий текст шага 1, без строки про прокси", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue(saved) });
    expect(await screen.findByText(/Найдите раздел с записями домена/)).toBeTruthy();
    expect(document.querySelector('[data-record="a"]')!.textContent).not.toContain("Прокси");
  });

  it("«Скопировать для ИИ» копирует задание с точными значениями и без лишнего", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    await open({ getBlog: vi.fn().mockResolvedValue(saved), getProbe: vi.fn().mockResolvedValue(cfProbe) });
    await waitFor(() => expect(document.querySelector("[data-provider='cloudflare']")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Скопировать для ИИ" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledOnce());
    const text = writeText.mock.calls[0][0] as string;
    expect(text).toContain("Значение: 159.194.252.11");
    expect(text).toContain("Значение: echo-blog-verify=" + "0".repeat(32));
    expect(text).toContain("в панели Cloudflare");
    // имя и логин пользователя, название клиента в задание не попадают
    expect(text).not.toContain("Иван");
    expect(text).not.toMatch(/\bi\b@|yandex_login/);
    // показанный текст совпадает со скопированным
    expect(document.querySelector("[data-ai-task] pre")!.textContent).toBe(text);
  });

  it("буфер недоступен: текст задания раскрывается, чтобы выделить вручную", async () => {
    Object.defineProperty(navigator, "clipboard", { value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) }, configurable: true });
    await open({ getBlog: vi.fn().mockResolvedValue(saved) });
    fireEvent.click(await screen.findByRole("button", { name: "Скопировать для ИИ" }));
    await waitFor(() => expect((document.querySelector("[data-ai-task] details") as HTMLDetailsElement).open).toBe(true));
  });

  it("неверное значение и «не найдена» у своих строк; блок «Если не получилось» только после проверки", async () => {
    const bad: BlogView = { ...saved, state: "blocked", dns: { status: "problem", problems: ["a_wrong"], checked_at: "2026-12-16T10:00:00+00:00" } };
    const { unmount } = render(
      <ApiProvider api={{ me: vi.fn().mockResolvedValue(me("owner")), getBlog: vi.fn().mockResolvedValue(saved) } as unknown as Api}>
        <SessionProvider>
          <MemoryRouter>
            <Ready />
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    await waitFor(() => expect(document.querySelector("[data-record]")).toBeTruthy());
    expect(document.querySelector("[data-trouble]")).toBeNull();
    expect(document.querySelector('[data-record="a"]')!.textContent).toContain("еще не проверяли");
    unmount();
    await open({ getBlog: vi.fn().mockResolvedValue(bad) });
    await waitFor(() => expect(document.querySelector("[data-trouble]")).toBeTruthy());
    expect(document.querySelector('[data-record="a"]')!.textContent).toContain("неверное значение");
    expect(document.querySelector('[data-record="txt"]')!.textContent).toContain("не найдена");
    expect(document.querySelector("[data-trouble]")!.textContent).toContain("Скопировать для ИИ");
  });
});
