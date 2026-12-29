import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeBlog } from "../api/client";
import { ApiRequestError, type Api, type BlogView, type Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { MemoryRouter } from "react-router-dom";
import { AUTO_CHECK_MS, BlogCard } from "./BlogCard";

const none: BlogView = {
  configured: false, state: "not_configured", version: "none", site_url: "https://a.ru", suggested_host: "blog.a.ru", enabled: false, host: null, description: "", metrika_id: null, indexable: true,
  records: null, primary_records: "a_txt", ownership: { verified: false, verified_at: null, method: null }, dns: { status: null, problems: [], checked_at: null }, issues: [],
};
const saved: BlogView = {
  ...none, version: "v1", configured: true, state: "unverified", enabled: true, host: "blog.a.ru", description: "О нас",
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
  // у свернутых блоков видно только заголовок
  card.querySelectorAll("details").forEach((d) => [...d.children].forEach((c) => c.tagName !== "SUMMARY" && c.remove()));
  card.querySelectorAll("[data-record]").forEach((e) => e.remove());
  const hints = [...document.querySelectorAll("section [data-record] .dns-hint")].map((e) => e.textContent ?? "");
  // подсказки у записей видны человеку: технические слова в них только в скобках «для специалиста»
  return [card.textContent ?? "", ...hints].join("\n").replace(/«DNS[^»]*»/g, "").replace(/\(для специалиста:[^)]*\)/g, "");
}

function Ready(props: Parameters<typeof BlogCard>[0]) {
  const { state } = useSession();
  return state.status === "ready" ? <BlogCard {...props} /> : null;
}

async function open(api: Partial<Api>, role: "owner" | "member" = "owner", props: Parameters<typeof BlogCard>[0] = {}) {
  const full = { me: vi.fn().mockResolvedValue(me(role)), ...api };
  render(
    <ApiProvider api={full as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Ready {...props} />
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}

describe("Блог на поддомене", () => {
  it("не подключен: подсказка имени, сохранение показывает записи DNS", async () => {
    const save = vi.fn().mockResolvedValue(saved);
    await open({ getBlog: vi.fn().mockResolvedValue(none), saveBlog: save });
    // имя подставлено само: поля нет, одна кнопка
    expect(await screen.findByText("blog.a.ru")).toBeTruthy();
    expect(screen.queryByLabelText("Адрес блога")).toBeNull();
    expect(screen.queryByLabelText(/Описание блога/)).toBeNull();
    expect(screen.getByText(/разрешаете поставить на него счетчик Метрики сайта/)).toBeTruthy(); // слова согласия allow_counter
    fireEvent.click(screen.getByRole("button", { name: "Подключить блог" }));
    expect(await screen.findByText("159.194.252.11")).toBeTruthy();
    expect(screen.getByText("_echo-blog.blog.a.ru")).toBeTruthy();
    expect(screen.getByText("Ждет подтверждения домена")).toBeTruthy();
    expect(save).toHaveBeenCalledWith({ host: "blog.a.ru", description: "", metrika_id: null, indexable: true, version: "none", place: "subdomain", allow_counter: true });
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
    // владение подтверждено, а адрес не откроется: не «Блог подключен», помеха видна без раскрытия
    expect(await screen.findByText(/^Домен подтвержден, но блог пока не откроется/)).toBeTruthy();
    expect(screen.queryByText(/выкладываем мы/)).toBeNull();
    expect(screen.getByText(/не разрешает выпуск защищенного соединения/).closest("details")).toBeNull();
  });

  it("запись CAA, из-за которой сертификат не выдадут: объяснение и повторная проверка (раунд 9 №1206)", async () => {
    const own = { verified: true, verified_at: "2026-12-14T10:00:00+00:00", method: "txt" as const };
    const bad: BlogView = { ...saved, state: "ready", ownership: own, dns: { status: "problem", problems: ["caa_critical"], checked_at: "2026-12-14T10:00:00+00:00" } };
    await open({ getBlog: vi.fn().mockResolvedValue(bad), checkBlog: vi.fn().mockResolvedValue({ ...bad, dns: { ...bad.dns, status: "ok", problems: [] } }) });
    expect(await screen.findByText(/запись CAA с незнакомым тегом/)).toBeTruthy();
    expect(screen.queryByText(/^Домен подтвержден\. Статьи/)).toBeNull();
    expect(screen.queryByText(/проверяем и сами/)).toBeNull();
    fireEvent.click(screen.getByText("Проверить запись"));
    expect(await screen.findByText(/^Домен подтвержден\. Статьи/)).toBeTruthy();
  });

  it("основной текст без технических слов: DNS, CAA, резолвер только в блоке «Подробнее для специалиста»", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue(saved) });
    expect(await screen.findByText("Откройте настройки домена")).toBeTruthy();
    expect(screen.getByText("Добавьте 2 записи")).toBeTruthy();
    expect(screen.getByText("Проверьте")).toBeTruthy();
    expect(plainText()).not.toMatch(/DNS|TXT|CAA|CNAME|AAAA|резолвер|регистратор/i);
  });

  it("адрес с путем в поле имени (случай владельца): подсказка у поля, «Подставить», без запроса", async () => {
    const save = vi.fn().mockResolvedValue(saved);
    await open({ getBlog: vi.fn().mockResolvedValue(none), saveBlog: save });
    fireEvent.click(await screen.findByRole("button", { name: "Другой адрес" }));
    const input = (await screen.findByLabelText("Адрес блога")) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "https://a.ru/blog/" } });
    fireEvent.click(screen.getByRole("button", { name: "Подключить блог" }));
    const note = await screen.findByRole("alert");
    expect(note.textContent).toContain("Адрес вида a.ru/blog сделать нельзя");
    expect(input.getAttribute("aria-describedby")).toContain("blog-host-note");
    expect(input.getAttribute("aria-invalid")).toBe("true");
    await waitFor(() => expect(document.activeElement).toBe(input));
    expect(save).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Подставить blog.a.ru" }));
    expect(input.value).toBe("blog.a.ru");
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Подключить блог" }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({ host: "blog.a.ru", description: "", metrika_id: null, indexable: true, version: "none", place: "subdomain", allow_counter: true }));
  });

  it("верное имя в виде адреса сохраняется очищенным", async () => {
    const save = vi.fn().mockResolvedValue(saved);
    await open({ getBlog: vi.fn().mockResolvedValue(none), saveBlog: save });
    fireEvent.click(await screen.findByRole("button", { name: "Другой адрес" }));
    const input = (await screen.findByLabelText("Адрес блога")) as HTMLInputElement;
    fireEvent.change(input, { target: { value: " https://www.blog.a.ru/ " } });
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Подключить блог" }));
    await waitFor(() => expect(save).toHaveBeenCalledWith({ host: "blog.a.ru", description: "", metrika_id: null, indexable: true, version: "none", place: "subdomain", allow_counter: true }));
  });

  it("адрес самого сайта: подсказка отдельного имени", async () => {
    const save = vi.fn();
    await open({ getBlog: vi.fn().mockResolvedValue(none), saveBlog: save });
    fireEvent.click(await screen.findByRole("button", { name: "Другой адрес" }));
    fireEvent.change(await screen.findByLabelText("Адрес блога"), { target: { value: "https://a.ru" } });
    fireEvent.click(screen.getByRole("button", { name: "Подключить блог" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Это адрес самого сайта");
    expect(save).not.toHaveBeenCalled();
  });

  it("ошибка имени понятным текстом, настройки не теряются", async () => {
    const save = vi.fn().mockRejectedValue(new ApiRequestError("host_taken", 409));
    await open({ getBlog: vi.fn().mockResolvedValue(saved), saveBlog: save });
    fireEvent.change(await screen.findByLabelText("Адрес блога"), { target: { value: "news" } });
    fireEvent.click(screen.getByText("Сохранить"));
    expect((await screen.findByRole("alert")).textContent).toMatch(/уже подтвердил другой клиент/);
    // у поля, а не баннером вверху карточки
    expect(screen.getByRole("alert").id).toBe("blog-host-note");
    expect(screen.getByLabelText("Адрес блога").getAttribute("aria-describedby")).toContain("blog-host-note");
    expect((screen.getByLabelText("Адрес блога") as HTMLInputElement).value).toBe("news");
  });

  it("выключение требует подтверждения", async () => {
    const off = vi.fn().mockResolvedValue({ ...none, configured: true, state: "disabled", host: "blog.a.ru" });
    await open({ getBlog: vi.fn().mockResolvedValue(saved), disableBlog: off });
    fireEvent.click(await screen.findByText("Выключить блог"));
    expect(off).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Да, выключить"));
    expect(await screen.findByText("Выключен")).toBeTruthy();
    expect(off).toHaveBeenCalledOnce();
    expect(off).toHaveBeenCalledWith(saved);
  });

  it("участник не владелец: настройки только читает", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue(saved) }, "member");
    expect(await screen.findByText(/меняет только владелец/)).toBeTruthy();
    expect(screen.queryByLabelText("Адрес блога")).toBeNull();
    expect((screen.getByText("Проверить запись") as HTMLButtonElement).disabled).toBe(true);
  });

  it("нет ответа сервера: сообщение, а не пустая карточка", async () => {
    await open({ getBlog: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    expect(await screen.findByText(/Нет связи с сервером/)).toBeTruthy();
  });

  it("сайт не сохранен: подключать нечего", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue({ ...none, site_url: null, suggested_host: null }) });
    expect(await screen.findByText(/Сначала сохраните адрес сайта/)).toBeTruthy();
    expect(screen.queryByLabelText("Адрес блога")).toBeNull();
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
    expect(screen.getByText("Добавьте запись")).toBeTruthy();
    expect(mainRecords()).toEqual(["cname"]);
    const spare = document.querySelector("[data-spare]")!;
    expect(spare.textContent).toContain("Тогда вместо нее добавьте эти две");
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
    expect(a.textContent).toContain("Если панель просит полное имя");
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
    expect(await screen.findByText(/Найдите записи домена/)).toBeTruthy();
    expect(document.querySelector('[data-record="a"]')!.textContent).not.toContain("Прокси");
  });

  it("«Скопировать задание» копирует задание с точными значениями и без лишнего", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    await open({ getBlog: vi.fn().mockResolvedValue(saved), getProbe: vi.fn().mockResolvedValue(cfProbe) });
    await waitFor(() => expect(document.querySelector("[data-provider='cloudflare']")).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Скопировать задание" }));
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
    fireEvent.click(await screen.findByRole("button", { name: "Скопировать задание" }));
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
    expect(document.querySelector("[data-trouble]")!.textContent).toContain("Скопировать задание");
  });
});

describe("меньше текста (замечание владельца 16.12)", () => {
  it("подключенный блог: настройки свернуты, блока «для специалиста» нет", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue(saved) });
    await screen.findByText("Откройте настройки домена");
    const settings = screen.getByText("Настройки блога").closest("details")!;
    expect(settings.open).toBe(false);
    expect(screen.queryByText("Подробнее для специалиста")).toBeNull();
    expect(screen.getByText(/Блог будет на адресе/).textContent).toContain("blog.a.ru");
  });

  it("домен подтвержден: одна строка «Домен подтвержден», записи свернуты", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue({ ...saved, state: "ready", ownership: { verified: true, verified_at: "2026-12-16T10:00:00Z", method: "txt" }, dns: { status: "ok", problems: [], checked_at: "2026-12-16T10:00:00Z" } }) });
    expect(await screen.findByText(/Домен подтвержден\. .*https:\/\/blog\.a\.ru\//)).toBeTruthy();
    expect(screen.getByText("Записи домена").closest("details")!.open).toBe(false);
    expect(document.querySelector("[data-ai-task]")).toBeNull();
  });
});

describe("Проверка записи без кнопки (Issue #499)", () => {
  const tick = () => act(() => vi.advanceTimersByTimeAsync(AUTO_CHECK_MS));
  const tried: BlogView = { ...saved, dns: { status: "problem", problems: ["a_missing"], checked_at: "2026-12-22T10:00:00+00:00" } };
  const timers = async (body: () => Promise<void>) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await body();
    } finally {
      vi.useRealTimers();
    }
  };
  const shown = () => screen.findByText("Ждет подтверждения домена");

  it("до первой проверки сам не спрашивает; после нажатия раз в 15 секунд до подтверждения", () =>
    timers(async () => {
      const ready: BlogView = { ...tried, state: "ready" };
      const check = vi.fn().mockResolvedValueOnce(tried).mockRejectedValueOnce(new ApiRequestError("rate_limited", 429)).mockResolvedValue(ready);
      await open({ getBlog: vi.fn().mockResolvedValue(saved), checkBlog: check });
      expect(await shown()).toBeTruthy();
      await tick();
      expect(check).not.toHaveBeenCalled();
      fireEvent.click(screen.getByText("Проверить запись"));
      await waitFor(() => expect(check).toHaveBeenCalledTimes(1));
      await act(async () => {}); // интервал заводит эффект после ответа проверки: без этого шаг часов мог пройти раньше него
      await tick();
      expect(check).toHaveBeenCalledTimes(2);
      expect(screen.queryByText(/Проверку уже запускали/)).toBeNull(); // отказ по частоте молчит
      await tick();
      await tick();
      await tick();
      expect(check).toHaveBeenCalledTimes(3);
    }));

  it("кнопка сразу после автопроверки: ошибки нет, проверка выполнена, когда предел прошел", () =>
    timers(async () => {
      const limited = new ApiRequestError("rate_limited", 429);
      const check = vi.fn().mockResolvedValueOnce(tried).mockRejectedValueOnce(limited).mockResolvedValue({ ...tried, state: "ready" });
      await open({ getBlog: vi.fn().mockResolvedValue(tried), checkBlog: check });
      expect(await shown()).toBeTruthy();
      await tick();
      expect(check).toHaveBeenCalledTimes(1);
      fireEvent.click(screen.getByText("Проверить запись"));
      expect(await screen.findByText("Проверяем запись…")).toBeTruthy();
      expect(screen.queryByText(/Проверку уже запускали/)).toBeNull();
      await act(() => vi.advanceTimersByTimeAsync(11_000));
      expect(check).toHaveBeenCalledTimes(3);
      expect(screen.queryByText(/Проверку уже запускали/)).toBeNull();
      expect(screen.queryByText("Ждет подтверждения домена")).toBeNull();
    }));

  it("участник и скрытая вкладка сами ничего не запускают; владелец не дольше 5 минут", () =>
    timers(async () => {
      const member = vi.fn().mockResolvedValue(tried);
      await open({ getBlog: vi.fn().mockResolvedValue(tried), checkBlog: member }, "member");
      expect(await shown()).toBeTruthy();
      await tick();
      expect(member).not.toHaveBeenCalled();
      cleanup();
      const hidden = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
      const check = vi.fn().mockResolvedValue(tried);
      await open({ getBlog: vi.fn().mockResolvedValue(tried), checkBlog: check });
      expect(await shown()).toBeTruthy();
      await tick();
      expect(check).not.toHaveBeenCalled();
      hidden.mockRestore();
      for (let i = 0; i < 25; i++) await tick();
      expect(check).toHaveBeenCalledTimes(20);
    }));
});

describe("Блог изменился, пока экран был открыт (решение 1429)", () => {
  const news: BlogView = { ...saved, version: "v2", state: "ready", host: "news.a.ru", description: "Новости", ownership: { verified: true, verified_at: "2026-12-23T10:00:00+00:00", method: "txt" } };
  const off: BlogView = { ...saved, version: "v3", state: "disabled", enabled: false };
  const refuse = () => vi.fn().mockRejectedValue(new ApiRequestError("blog_changed", 409));
  const text = (re: RegExp) => screen.findByText((_, e) => e?.className?.includes("banner") === true && re.test(e.textContent ?? ""));
  const field = (label: RegExp | string) => screen.getByLabelText(label) as HTMLInputElement;

  it("«Да, выключить» о прежнем имени: вопрос закрыт, видно новое имя", async () => {
    await open({ getBlog: vi.fn().mockResolvedValueOnce(saved).mockResolvedValue(news), disableBlog: refuse() });
    fireEvent.click(await screen.findByText("Выключить блог"));
    fireEvent.click(screen.getByText("Да, выключить"));
    expect(await text(/ваше действие не выполнено.*news\.a\.ru/)).toBeTruthy();
    expect(screen.queryByText("Да, выключить")).toBeNull();
    expect(field("Адрес блога").value).toBe("news.a.ru");
  });

  it("описание из старой формы: введенное остается, адрес новый, повтор идет с новой версией", async () => {
    const save = refuse().mockRejectedValueOnce(new ApiRequestError("blog_changed", 409)).mockResolvedValue({ ...news, description: "Мое" });
    await open({ getBlog: vi.fn().mockResolvedValueOnce(saved).mockResolvedValue(news), saveBlog: save });
    fireEvent.click(await screen.findByText("Настройки блога"));
    fireEvent.change(field(/Описание блога/), { target: { value: "Мое" } });
    fireEvent.click(screen.getByText("Сохранить"));
    expect(await text(/ваше действие не выполнено/)).toBeTruthy();
    expect(save.mock.calls[0][0]).toMatchObject({ host: "blog.a.ru", version: "v1" });
    expect(field(/Описание блога/).value).toBe("Мое");
    fireEvent.click(screen.getByText("Сохранить"));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(save.mock.calls[1][0]).toMatchObject({ host: "news.a.ru", description: "Мое", version: "v2" });
    await waitFor(() => expect(screen.queryByText(/не выполнено/)).toBeNull());
  });

  it("блог выключили в другом окне: введенное описание видно текстом", async () => {
    await open({ getBlog: vi.fn().mockResolvedValueOnce(saved).mockResolvedValue(off), saveBlog: refuse() });
    fireEvent.click(await screen.findByText("Настройки блога"));
    fireEvent.change(field(/Описание блога/), { target: { value: "Мое" } });
    fireEvent.click(screen.getByText("Сохранить"));
    expect(await text(/Сейчас блог выключен\..*«Мое»/)).toBeTruthy();
  });

  it("экран вокруг перечитывается после отказа, только пока нет несохраненного ввода", async () => {
    const onChange = vi.fn();
    await open({ getBlog: vi.fn().mockResolvedValueOnce(saved).mockResolvedValue(news), saveBlog: refuse() }, "owner", { onChange });
    fireEvent.click(await screen.findByText("Настройки блога"));
    fireEvent.change(field(/Описание блога/), { target: { value: "Мое" } });
    fireEvent.click(screen.getByText("Сохранить"));
    expect(await text(/ваше действие не выполнено/)).toBeTruthy();
    expect(onChange).not.toHaveBeenCalled();
    cleanup();
    await open({ getBlog: vi.fn().mockResolvedValueOnce(saved).mockResolvedValue(news), disableBlog: refuse() }, "owner", { onChange });
    fireEvent.click(await screen.findByText("Выключить блог"));
    fireEvent.click(screen.getByText("Да, выключить"));
    expect(await text(/ваше действие не выполнено/)).toBeTruthy();
    expect(onChange).toHaveBeenCalledOnce();
  });

  it("при ответе «в разделе сайта» выключенный в другом окне блог оставляет сообщение, а не пустое место", async () => {
    const ready: BlogView = { ...news, version: "v1" };
    await open({ getBlog: vi.fn().mockResolvedValueOnce(ready).mockResolvedValue(off), saveBlog: refuse() }, "owner", { onlyIfEnabled: true });
    fireEvent.change(await screen.findByLabelText(/Описание блога/), { target: { value: "Мое" } });
    fireEvent.click(screen.getByText("Сохранить"));
    expect(await text(/Сейчас блог выключен\..*«Мое»/)).toBeTruthy();
    expect(screen.queryByText("Подключить блог")).toBeNull();
  });

  it("перечитать не вышло: просим обновить страницу, вопрос закрыт", async () => {
    await open({ getBlog: vi.fn().mockResolvedValueOnce(saved).mockRejectedValue(new ApiRequestError("network", 0)), disableBlog: refuse() });
    fireEvent.click(await screen.findByText("Выключить блог"));
    fireEvent.click(screen.getByText("Да, выключить"));
    expect(await screen.findByText(/Обновите страницу и повторите/)).toBeTruthy();
    expect(screen.queryByText("Да, выключить")).toBeNull();
  });

  it("автопроверка принесла другой блог: форма и вопрос не остаются от прежнего", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const tried: BlogView = { ...saved, dns: { status: "problem", problems: ["a_missing"], checked_at: "2026-12-22T10:00:00+00:00" } };
      const save = vi.fn().mockResolvedValue(news);
      await open({ getBlog: vi.fn().mockResolvedValue(tried), checkBlog: vi.fn().mockResolvedValue(news), saveBlog: save });
      fireEvent.click(await screen.findByText("Настройки блога"));
      fireEvent.change(field(/счетчика/), { target: { value: "12345" } });
      fireEvent.click(screen.getByText("Выключить блог"));
      await act(() => vi.advanceTimersByTimeAsync(AUTO_CHECK_MS));
      expect(await text(/блог изменился/)).toBeTruthy();
      expect(screen.queryByText(/не выполнено/)).toBeNull();
      expect(screen.queryByText("Да, выключить")).toBeNull();
      fireEvent.click(screen.getByText("Сохранить"));
      await waitFor(() => expect(save).toHaveBeenCalledWith(expect.objectContaining({ host: "news.a.ru", description: "Новости", metrika_id: "12345", version: "v2" })));
    } finally {
      vi.useRealTimers();
    }
  });

  it("домен подтвердился сам, пока висит вопрос «Выключить?»: вопрос закрывается, настройки прежние", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const tried: BlogView = { ...saved, dns: { status: "problem", problems: ["a_missing"], checked_at: "2026-12-22T10:00:00+00:00" } };
      await open({ getBlog: vi.fn().mockResolvedValue(tried), checkBlog: vi.fn().mockResolvedValue({ ...news, version: "v1", host: "blog.a.ru" }) });
      fireEvent.click(await screen.findByText("Выключить блог"));
      await act(() => vi.advanceTimersByTimeAsync(AUTO_CHECK_MS));
      expect(await text(/подтвердился домен/)).toBeTruthy();
      expect(screen.queryByText("Да, выключить")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("Блог живет сам (Issue #499)", () => {
  const missing: BlogView = { ...saved, dns: { status: "problem", problems: ["a_missing"], checked_at: "2026-12-14T10:00:00+00:00" } };

  it("запись не появилась за два дня: подсказка, что проверить; кнопка говорит серверу, что нажал человек", async () => {
    const check = vi.fn().mockResolvedValue({ ...missing, record_overdue: true });
    await open({ getBlog: vi.fn().mockResolvedValue({ ...missing, record_overdue: true }), checkBlog: check });
    expect(await screen.findByText(/Прошло больше двух дней, а домен все еще не подтвержден/)).toBeTruthy();
    const help = document.querySelector("[data-trouble]")?.textContent ?? "";
    expect(help).toContain("напишите нам");
    expect(help).not.toContain("до суток");
    expect(document.body.textContent).not.toContain("доходят до суток");
    expect(screen.queryByText(/проверяем и сами двое суток/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Проверить запись" }));
    await waitFor(() => expect(check).toHaveBeenCalledWith(true));
  });

  it("до двух дней подсказки нет", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue({ ...missing, record_overdue: false }) });
    expect(await screen.findByText("Проверить запись")).toBeTruthy();
    expect(screen.queryByText(/Прошло больше двух дней/)).toBeNull();
    expect(document.querySelector("[data-trouble]")).toBeTruthy();
  });

  it("блог уже открывался: так и пишем", async () => {
    const live: BlogView = { ...saved, state: "ready", ownership: { verified: true, verified_at: "2026-12-14T10:00:00+00:00", method: "cname" }, dns: { status: "ok", problems: [], checked_at: "2026-12-14T10:00:00+00:00" }, opens_https: true };
    await open({ getBlog: vi.fn().mockResolvedValue(live) });
    expect(await screen.findByText(/Блог открывается по адресу/)).toBeTruthy();
    expect(screen.queryByText(/открывается с выхода первой статьи/)).toBeNull();
  });
});
