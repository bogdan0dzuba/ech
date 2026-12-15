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
  records: null, ownership: { verified: false, verified_at: null }, dns: { status: null, problems: [], checked_at: null }, issues: [],
};
const saved: BlogView = {
  ...none, configured: true, state: "unverified", enabled: true, host: "blog.a.ru", description: "О нас",
  records: { a: { type: "A", name: "blog.a.ru", value: "159.194.252.11" }, txt: { type: "TXT", name: "_echo-blog.blog.a.ru", value: "echo-blog-verify=" + "0".repeat(32) } },
};
const me = (role: "owner" | "member"): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "i", email: null, yandex_linked: true },
  client: { id: "c", name: "А", slug: "a" }, platform_role: "client", membership_role: role, admin_sections: [], connections: [], site: { url: "https://a.ru", engine: "tilda", metrika_counter_id: null, webmaster_host_id: null },
});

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
    expect(await screen.findByText(/Проверка не получила ответа/)).toBeTruthy();
    expect(screen.queryByText("в порядке")).toBeNull();
    expect(screen.getAllByText("нет данных").length).toBeGreaterThan(0);
  });

  it("проблемы DNS словами, подтвержденный домен, ошибки запросов", async () => {
    const bad: BlogView = { ...saved, dns: { status: "problem", problems: ["aaaa_present", "caa_blocks", "zzz"], checked_at: "2026-12-14T10:00:00+00:00" } };
    const check = vi.fn().mockRejectedValueOnce(new ApiRequestError("rate_limited", 429)).mockResolvedValueOnce({ ...bad, state: "ready", ownership: { verified: true, verified_at: "2026-12-14T10:00:00+00:00" } });
    await open({ getBlog: vi.fn().mockResolvedValue(bad), checkBlog: check });
    expect(await screen.findByText(/для специалиста: запись AAAA/)).toBeTruthy();
    expect(screen.getByText(/не разрешает выпуск защищенного соединения/)).toBeTruthy();
    expect(screen.getByText(/код: zzz/)).toBeTruthy();
    expect(screen.getByText("нужная запись не найдена")).toBeTruthy();
    fireEvent.click(screen.getByText("Проверить запись"));
    expect(await screen.findByText(/Проверку уже запускали/)).toBeTruthy();
    fireEvent.click(screen.getByText("Проверить запись"));
    expect(await screen.findByText("Домен подтвержден")).toBeTruthy();
    expect(screen.getByText(/выкладываем мы/)).toBeTruthy();
  });

  it("основной текст без технических слов: DNS, CAA, резолвер только в блоке «Подробнее для специалиста»", async () => {
    await open({ getBlog: vi.fn().mockResolvedValue(saved) });
    expect(await screen.findByText("Что сделать, три шага")).toBeTruthy();
    const details = document.querySelector("details");
    expect(details?.textContent).toContain("Подробнее для специалиста");
    // Все, что видно без раскрытия: карточка без блока специалиста и без самой таблицы записей (в ней значения копируются как есть).
    const card = document.querySelector("section")!.cloneNode(true) as HTMLElement;
    card.querySelector("details")?.remove();
    card.querySelector("table")?.remove();
    expect(card.textContent).not.toMatch(/DNS|TXT|CAA|CNAME|AAAA|резолвер|регистратор/i);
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
