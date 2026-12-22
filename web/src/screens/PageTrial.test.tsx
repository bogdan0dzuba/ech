import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { normalizePageWatch } from "../api/client";
import { ApiProvider } from "../api/context";
import { demoPageWatch } from "../api/mockPageWatch";
import { ApiRequestError, type Api, type Me, type PageTrial, type PageWatch } from "../api/types";
import { SessionProvider } from "../auth/session";
import { PageTrialBlock } from "./PageTrial";
import { PageWatchPanel } from "./PageWatch";

const on = { enabled: true, hold_new: false, decided: [] };
const base: PageTrial = { running: null, last: null, can_start: false, apply_days: 14, watch_days: 14 };
const done = (result: NonNullable<PageTrial["last"]>["result"], reason: string | null = null): PageTrial => ({
  ...base, last: { result, reason, finished_at: "2027-01-11T06:00:00Z", link: { read: 7, pages: 20 }, control: { read: 1, pages: 20 } },
});

function panel(first: PageWatch, role: "owner" | "member" = "owner", over: Record<string, unknown> = {}) {
  const api = {
    me: vi.fn(async () => ({ user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true }, client: { id: "p", name: "Сайт", slug: "site" }, membership_role: role, platform_role: "client", admin_sections: [], connections: [], site: null }) as unknown as Me),
    getPageWatch: vi.fn(async () => first),
    setPageTrial: vi.fn(async (start: boolean) => demoPageWatch(true, { ...on, trial: start })),
    ...over,
  };
  render(<MemoryRouter><ApiProvider api={api as unknown as Api}><SessionProvider><PageWatchPanel onEdit={vi.fn()} /></SessionProvider></ApiProvider></MemoryRouter>);
  return api;
}
const button = (name: string) => screen.findByRole("button", { name, hidden: true });

describe("Проверка ссылок", () => {
  it("владелец начинает и останавливает, у контрольной страницы кнопок нет", async () => {
    const api = panel(demoPageWatch(true, on));
    expect(await screen.findByText(/Каждую ссылку вы согласуете отдельно/)).toBeTruthy();
    fireEvent.click(await button("Начать проверку ссылок"));
    await waitFor(() => expect(api.setPageTrial).toHaveBeenCalledWith(true));
    expect(await screen.findByText(/готово 0 из 20/)).toBeTruthy();
    const control = document.querySelector('[data-row="/podsvetka-kuhni/"]') as HTMLElement;
    expect(control.textContent).toContain("контрольная: не трогаем");
    expect(control.querySelector("button")).toBeNull();
    const linked = document.querySelector('[data-row="/uhod-za-stoleshnicej/"]') as HTMLElement;
    expect(linked.textContent).toContain("в проверке: нужна ссылка");
    expect(linked.querySelectorAll("button")).toHaveLength(1);
    expect(document.querySelectorAll('[data-role="trial-todo"] button')).toHaveLength(2);
    fireEvent.click(await button("Остановить без итога"));
    await waitFor(() => expect(api.setPageTrial).toHaveBeenLastCalledWith(false));
  });

  it("участник видит, но не начинает", async () => {
    panel(demoPageWatch(true, on), "member");
    expect(await screen.findByText(/Начать проверку может владелец/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Начать проверку ссылок", hidden: true })).toBeNull();
  });

  it("отказ сервера виден словами", async () => {
    panel(demoPageWatch(true, on), "owner", { setPageTrial: vi.fn(async () => { throw new ApiRequestError("edit_off", 409); }) });
    fireEvent.click(await button("Начать проверку ссылок"));
    expect((await screen.findByRole("alert")).textContent).toContain("включите «Правку страниц»");
  });

  it("очередь ссылок пуста: итог все равно виден", async () => {
    panel({ ...demoPageWatch(true, on), groups: [], trial: done("helped") });
    expect(await screen.findByText(/со ссылкой 7 из 20, без ссылки 1 из 20/)).toBeTruthy();
  });

  it("недоказанное не выдается за бесполезное, без данных чисел нет", () => {
    const { rerender, container } = render(<PageTrialBlock trial={done("not_proven")} busy={false} onSet={null} />);
    expect(container.textContent).toContain("не доказана");
    rerender(<PageTrialBlock trial={done("no_data", "few_links")} busy={false} onSet={null} />);
    expect(container.textContent).toContain("меньше чем на 80%");
    expect(container.textContent).not.toContain("7 из 20");
    rerender(<PageTrialBlock trial={base} busy={false} onSet={null} />);
    expect(container.textContent).toBe("");
  });

  it("срок прошел, а ответы собираются: прошедшую дату итога не обещаем", () => {
    const running = { started_at: "2020-01-01T00:00:00Z", apply_until: "2020-01-15T00:00:00Z", check_from: "2020-01-29T00:00:00Z", linked: 20, pages: 20, todo: [] };
    const { container } = render(<PageTrialBlock trial={{ ...base, running }} busy={false} onSet={null} />);
    expect(container.textContent).toContain("собираем последние ответы");
    expect(container.textContent).not.toContain("итог после");
  });

  it("битый ответ: незнакомый итог пропущен, прежний сервер проверки не знает", () => {
    const raw = { enabled: true, gate: {}, groups: [] };
    expect(normalizePageWatch(raw).trial).toBeNull();
    expect(normalizePageWatch({ ...raw, trial: { last: { result: "win" }, running: null } }).trial).toEqual(base);
    expect(normalizePageWatch({ ...raw, trial: done("worse") }).trial).toEqual(done("worse"));
  });
});
