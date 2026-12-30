import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type EngineState } from "../api/types";
import EngineStatus from "./EngineStatus";

afterEach(cleanup);

const calm: EngineState = {
  generated_at: "2026-12-29T08:00:00+00:00",
  clients: { total: 3, deleted: 0, failed: 0 },
  connections: { yandex: { active: 3, needs_action: 0, revoked: 0, none: 0 }, google: { active: 1, needs_action: 0, revoked: 0, none: 2 } },
  site: { connected: 3 },
  channels: { tg: 0, vk: 0, threads: 0 },
  channels_broken: 0,
  sources: { goals: { ok: 3 }, indexing: { ok: 3 }, google_search: { ok: 1 }, google_traffic: { not_connected: 3 }, speed: { ok: 3 } },
  publications: { statuses: { published: 2 }, publisher: "on", restore_check: 0, alerts_overdue: 0 },
  attention: { unknown: 0, unknown_needs_human: 0, failed: 0, awaiting_needs_human: 0, revision_requested: 0, rejected: 0 },
  jobs: { total: 20, known: 20, last_run_at: "2026-12-29T07:58:00+00:00", failing: [], silent: [] },
};

function draw(getEngineState: Api["getEngineState"]) {
  render(<ApiProvider api={{ getEngineState, getPublisherGuard: async () => ({ held: false }) } as unknown as Api}><MemoryRouter><EngineStatus /></MemoryRouter></ApiProvider>);
}

const card = async (name: string) => within(await screen.findByRole("region", { name }));

describe("«Состояние движка» (Issue #1100)", () => {
  it("спокойно: ничего не ждет человека, нули в подключениях не перечисляются", async () => {
    draw(vi.fn().mockResolvedValue(calm));
    expect((await card("Требует человека")).getByText("Сейчас ничего не ждет человека.")).toBeTruthy();
    expect((await card("Подключения")).getByText("подключен у 3 из 3")).toBeTruthy();
    expect((await card("Подключения")).getByText("подключен у 1 из 3; не подключали: 2")).toBeTruthy();
    expect((await card("Фоновые работы")).getByText(/Отчитались 20 из 20\. Последний прогон: 29\.12\.2026, 10:58 МСК\. Сбоев нет\./)).toBeTruthy();
    expect(screen.queryByText(/удаленные/)).toBeNull();
  });

  it("каждая причина своей строкой, со ссылкой туда, где ее решают", async () => {
    draw(vi.fn().mockResolvedValue({
      ...calm,
      clients: { total: 3, deleted: 1, failed: 1 },
      connections: { ...calm.connections, google: { active: 0, needs_action: 2, revoked: 0, none: 1 } },
      site: { error: 1, team_pending: 1, connected: 1 },
      publications: { statuses: { failed: 2, unknown: 1, odd_code: 4 }, publisher: "hold", restore_check: 3, alerts_overdue: 5 },
      channels_broken: 1,
      sources: { ...calm.sources, goals: { error: 1, stale: 2 }, google_search: { error: 1 } },
      attention: { unknown: 1, unknown_needs_human: 1, failed: 2, awaiting_needs_human: 0, revision_requested: 0, rejected: 1 },
      jobs: { total: 20, known: 19, last_run_at: "2026-12-29T06:00:00+00:00", failing: [{ title: "Письма клиентам", errors: 4, last_ok_at: null, overdue: true }, { title: "Поиск застрявших клиентов", errors: 1, last_ok_at: null, overdue: false }], silent: [{ title: "Правка страниц", errors: 0, last_ok_at: null }] },
    } satisfies EngineState));
    const wait = await card("Требует человека");
    expect(wait.getByRole("link", { name: "Публикация не вышла" }).getAttribute("href")).toBe("/admin/clients#decisions");
    expect(wait.getByRole("link", { name: "Нужно переподключить Google" }).getAttribute("href")).toBe("/admin/clients?reason=google");
    expect(wait.getAllByRole("listitem").map((x) => x.textContent)).toEqual([
      "Отправка остановлена, снять запрет можно в блоке выше",
      "Неясно, вышла ли публикация1",
      "Публикация не вышла2",
      "Клиент отклонил статью1",
      "Публикации ждут сверки после восстановления базы3",
      "Оповещения о публикациях не доставлены больше часа5",
      "Нужно переподключить Google2",
      "Нужно переподключить канал анонсов1",
      "Метрика: сбор со сбоем или числа устарели3",
      "Google Search Console: сбор со сбоем или числа устарели1",
      "Сломалось подключение сайта1",
      "Подключение сайта ждет нас1",
      "Фоновые работы давно не отмечались",
      "Фоновые работы долго не удаются, подробности ниже2",
      "Клиентов не удалось посчитать1",
    ]);
    expect(screen.getByText(/удаленные \(1\) не считаются/)).toBeTruthy();
    const jobs = await card("Фоновые работы");
    expect(jobs.getByText("ошибок подряд: 4, удачный проход: не было")).toBeTruthy();
    expect(jobs.getByText("перестала отмечаться")).toBeTruthy();
    const posts = await card("Публикации");
    expect(posts.getByText("Не вышли")).toBeTruthy();
    expect(posts.queryByText("Выходят сейчас")).toBeNull();
  });

  it("работы отметились не все или ни одной: это не «сбоев нет»", async () => {
    draw(vi.fn().mockResolvedValue({ ...calm, jobs: { ...calm.jobs, known: 19 } }));
    expect((await card("Фоновые работы")).getByText(/У отчитавшихся сбоев нет\./)).toBeTruthy();
    cleanup();
    draw(vi.fn().mockResolvedValue({ ...calm, jobs: { ...calm.jobs, known: 0, last_run_at: null } }));
    expect((await card("Фоновые работы")).queryByText(/сбоев нет/i)).toBeNull();
    expect((await card("Требует человека")).getByText("Фоновые работы давно не отмечались")).toBeTruthy();
  });

  it("админ без прав владельца видит отказ, а не пустой экран", async () => {
    draw(vi.fn().mockRejectedValue(new ApiRequestError("super_admin_only", 403)));
    expect(await screen.findByText(/суперадмин/i)).toBeTruthy();
  });

  it("сбой сервера: можно повторить", async () => {
    const get = vi.fn().mockRejectedValueOnce(new Error("x")).mockResolvedValue(calm);
    draw(get);
    await userEvent.click(await screen.findByRole("button", { name: /Повторить/ }));
    expect(await screen.findByRole("region", { name: "Подключения" })).toBeTruthy();
  });
});
