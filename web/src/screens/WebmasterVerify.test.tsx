import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeWebmaster } from "../api/client";
import { ApiRequestError, type Api, type WebmasterStatus } from "../api/types";
import { checkOutcome, WebmasterVerify } from "./WebmasterVerify";

const base: WebmasterStatus = { site: "https://a.ru", host_id: null, host_url: null, host_mismatch: false, state: null, method: null, fail_reason: null, fail_text: null, checked_at: null, instructions: null };
const added: WebmasterStatus = {
  ...base,
  host_id: "https:a.ru:443",
  host_url: "https://a.ru",
  state: "not_started",
  instructions: { META_TAG: { where: "в head", code: '<meta name="yandex-verification" content="U1" />' }, DNS: { where: "TXT", record_type: "TXT", value: "yandex-verification: U1" } },
};

function open(api: Partial<Api>, onVerified = vi.fn()) {
  render(
    <ApiProvider api={api as Api}>
      <WebmasterVerify onVerified={onVerified} />
    </ApiProvider>,
  );
  return onVerified;
}

describe("Подтверждение прав в Вебмастере", () => {
  it("сайт не добавлен: кнопка добавляет и показывает код", async () => {
    const add = vi.fn().mockResolvedValue(added);
    open({ webmasterStatus: vi.fn().mockResolvedValue(base), webmasterAdd: add });
    fireEvent.click(await screen.findByText("Добавить сайт в Вебмастер"));
    expect(await screen.findByText('<meta name="yandex-verification" content="U1" />')).toBeTruthy();
    expect(add).toHaveBeenCalledOnce();
  });

  it("выбор способа и запуск проверки; подтверждено: сообщает мастеру", async () => {
    const verify = vi.fn().mockResolvedValue({ ...added, state: "verified", instructions: null });
    const done = open({ webmasterStatus: vi.fn().mockResolvedValue(added), webmasterVerify: verify });
    fireEvent.click(await screen.findByLabelText("Запись у компании, где управляется домен"));
    expect(screen.getByText("yandex-verification: U1")).toBeTruthy();
    fireEvent.click(screen.getByText("Я разместил, проверить"));
    await waitFor(() => expect(done).toHaveBeenCalled());
    expect(verify).toHaveBeenCalledWith("DNS");
    expect(await screen.findByText("Сайт подтвержден")).toBeTruthy();
  });

  it("«Скопировать задание» копирует задание для выбранного способа; подтвержденному не показывается", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    open({ webmasterStatus: vi.fn().mockResolvedValue(added) });
    fireEvent.click(await screen.findByRole("button", { name: "Скопировать задание" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    expect(writeText.mock.calls[0][0]).toContain('<meta name="yandex-verification" content="U1" />');
    fireEvent.click(screen.getByLabelText("Запись у компании, где управляется домен"));
    fireEvent.click(screen.getByRole("button", { name: "Скопировать задание" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(2));
    expect(writeText.mock.calls[1][0]).toContain("Значение: yandex-verification: U1");
    expect(writeText.mock.calls[1][0]).toContain("dig +short TXT a.ru @1.1.1.1");
    // способ без кода от Яндекса: задания нет
    fireEvent.click(screen.getByLabelText("Файл в корне сайта (HTML-файл)"));
    expect(screen.queryByRole("button", { name: "Скопировать задание" })).toBeNull();
  });

  it("отказ Яндекса показан словами, ошибка запроса понятным текстом", async () => {
    const check = vi.fn().mockRejectedValue(new ApiRequestError("webmaster_rate_limited", 429));
    open({ webmasterStatus: vi.fn().mockResolvedValue({ ...added, state: "failed", fail_text: "Яндекс не нашел метатег на главной странице" }), webmasterCheck: check });
    expect(await screen.findByText(/Яндекс не нашел метатег/)).toBeTruthy();
    fireEvent.click(screen.getByText("Проверить права"));
    expect(await screen.findByText(/Вебмастер уже запрашивали/)).toBeTruthy();
  });

  it("нет ответа сервера: «Нет данных», не «не подтверждено»", async () => {
    open({ webmasterStatus: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    expect(await screen.findByText(/Нет данных о подтверждении прав/)).toBeTruthy();
  });

  it("состояние неизвестно: «Еще не проверяли», а не «Проверено: нет данных»", async () => {
    open({ webmasterStatus: vi.fn().mockResolvedValue({ ...added, state: null, instructions: null }) });
    expect(await screen.findByText("Еще не проверяли")).toBeTruthy();
    expect(screen.getByText(/Проверку отсюда еще не запускали/)).toBeTruthy();
    expect(screen.queryByText(/нет данных/i)).toBeNull();
  });

  it("итог «Проверить права» уходит на экран шага: подтверждено, отказ чтения, отказ Яндекса, прочее", async () => {
    const seen: string[] = [];
    const onChecked = (r: { text: string } | null) => { if (r) seen.push(r.text); };
    const check = vi.fn().mockResolvedValueOnce({ ...added, state: "verified", instructions: null }).mockRejectedValueOnce(new ApiRequestError("webmaster_forbidden", 403)).mockRejectedValueOnce(new ApiRequestError("webmaster_rate_limited", 429));
    render(
      <ApiProvider api={{ webmasterStatus: vi.fn().mockResolvedValue({ ...added, state: null, instructions: null }), webmasterCheck: check } as unknown as Api}>
        <WebmasterVerify onVerified={vi.fn()} onChecked={onChecked} primary />
      </ApiProvider>,
    );
    const button = await screen.findByRole("button", { name: "Проверить права" });
    expect(button.className).toContain("primary");
    fireEvent.click(button);
    await waitFor(() => expect(seen).toHaveLength(1));
    expect(seen[0]).toMatch(/сайт в Вебмастере подтвержден.*ближайший ежедневный сбор/);
    fireEvent.click(screen.getByRole("button", { name: "Проверить права" }));
    await waitFor(() => expect(seen).toHaveLength(2));
    expect(seen[1]).toMatch(/отказал в проверке из кабинета.*Возможная причина.*Повторять проверку без изменений не нужно/)
    expect(seen[1]).not.toMatch(/Права доступа|по-прежнему/);
    // прочие ошибки не итог проверки: общая плашка ошибки, итога нет
    fireEvent.click(screen.getByRole("button", { name: "Проверить права" }));
    expect(await screen.findByText(/Вебмастер уже запрашивали/)).toBeTruthy();
    expect(seen).toHaveLength(2);
  });
});

describe("итог «Проверить права»: таблица исходов (checkOutcome)", () => {
  const cases: [string, Parameters<typeof checkOutcome>[0], "ok" | "warn" | null, RegExp | null][] = [
    ["подтвержден, чтение ok", { state: "verified", read: "ok" }, "ok", /Яндекс отдал сводку по сайту.*Остальные числа соберет/],
    ["подтвержден, чтение отказано", { state: "verified", read: "refused" }, "warn", /снова отказал в чтении сайта/],
    ["подтвержден, данных у Яндекса нет", { state: "verified", read: "pending" }, "ok", /данных по нему у Яндекса сейчас нет/],
    ["подтвержден, чтение неизвестно", { state: "verified", read: "unknown" }, "ok", /ближайший ежедневный сбор/],
    ["подтвержден, без поля read", { state: "verified" }, "ok", /ближайший ежедневный сбор/],
    ["подтвержден, read null", { state: "verified", read: null }, "ok", /ближайший ежедневный сбор/],
    ["Яндекс еще проверяет", { state: "checking" }, "warn", /еще проверяет/],
    ["не начато", { state: "not_started" }, "warn", /не подтвердил права/],
    ["не удалось", { state: "failed" }, "warn", /не подтвердил права/],
    ["ошибка Яндекса", { state: "yandex_error" }, "warn", /ответил ошибкой/],
    ["нет состояния", { state: null }, "warn", /Нет данных/],
    ["403 кнопки", { error: new ApiRequestError("webmaster_forbidden", 403) }, "warn", /нет разрешения на проверку сайта/],
    ["иная ошибка", { error: new ApiRequestError("network", 0) }, null, null],
    ["не ошибка API", { error: new Error("x") }, null, null],
  ];
  it.each(cases)("%s", (_name, input, tone, text) => {
    const out = checkOutcome(input);
    if (tone === null) return expect(out).toBeNull();
    expect(out?.tone).toBe(tone);
    expect(out?.text).toMatch(text as RegExp);
    expect(out?.text).toMatch(/^Проверили только что: /);
  });
});

describe("один код webmaster_forbidden у разных кнопок", () => {
  it("«Добавить сайт» и «Проверить права» называют одну возможную причину: нет разрешения Яндекса, а не права доступа", async () => {
    const forbidden = new ApiRequestError("webmaster_forbidden", 403);
    const { errorText } = await import("../errors");
    expect(errorText(forbidden)).toMatch(/нужно отдельное разрешение/);
    const seen: string[] = [];
    render(
      <ApiProvider api={{ webmasterStatus: vi.fn().mockResolvedValue({ ...added, state: null, instructions: null }), webmasterCheck: vi.fn().mockRejectedValue(forbidden) } as unknown as Api}>
        <WebmasterVerify onVerified={vi.fn()} onChecked={(r) => { if (r) seen.push(r.text); }} />
      </ApiProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "Проверить права" }));
    await waitFor(() => expect(seen).toHaveLength(1));
    expect(seen[0]).toMatch(/нет разрешения на проверку сайта/);
  });
});

describe("разбор ответа Вебмастера", () => {
  it("чтение сайта после проверки (Issue #758): известные значения проходят, прочее = null", () => {
    for (const v of ["ok", "refused", "unknown"]) expect(normalizeWebmaster({ ...base, read: v }).read).toBe(v);
    for (const v of ["weird", 1, true, null, undefined]) expect(normalizeWebmaster({ ...base, read: v }).read).toBeNull();
  });

  it("неизвестное состояние = null, лишние поля отброшены", () => {
    const s = normalizeWebmaster({ ...base, state: "weird", extra: 1, instructions: { META_TAG: { where: "w", code: "c", token: "x" } } });
    expect(s.state).toBeNull();
    expect(s.instructions?.META_TAG).toEqual({ where: "w", code: "c" });
    expect("extra" in s).toBe(false);
  });
});
