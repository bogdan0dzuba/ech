import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeWebmaster } from "../api/client";
import { ApiRequestError, type Api, type WebmasterStatus } from "../api/types";
import { WebmasterVerify } from "./WebmasterVerify";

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

  it("отказ Яндекса показан словами, ошибка запроса понятным текстом", async () => {
    const check = vi.fn().mockRejectedValue(new ApiRequestError("webmaster_rate_limited", 429));
    open({ webmasterStatus: vi.fn().mockResolvedValue({ ...added, state: "failed", fail_text: "Яндекс не нашел метатег на главной странице" }), webmasterCheck: check });
    expect(await screen.findByText(/Яндекс не нашел метатег/)).toBeTruthy();
    fireEvent.click(screen.getByText("Обновить состояние"));
    expect(await screen.findByText(/Вебмастер уже запрашивали/)).toBeTruthy();
  });

  it("нет ответа сервера: «Нет данных», не «не подтверждено»", async () => {
    open({ webmasterStatus: vi.fn().mockRejectedValue(new ApiRequestError("network", 0)) });
    expect(await screen.findByText(/Нет данных о подтверждении прав/)).toBeTruthy();
  });

  it("состояние неизвестно: бейдж «Нет данных»", async () => {
    open({ webmasterStatus: vi.fn().mockResolvedValue({ ...added, state: null, instructions: null }) });
    expect(await screen.findByText("Нет данных")).toBeTruthy();
  });
});

describe("разбор ответа Вебмастера", () => {
  it("неизвестное состояние = null, лишние поля отброшены", () => {
    const s = normalizeWebmaster({ ...base, state: "weird", extra: 1, instructions: { META_TAG: { where: "w", code: "c", token: "x" } } });
    expect(s.state).toBeNull();
    expect(s.instructions?.META_TAG).toEqual({ where: "w", code: "c" });
    expect("extra" in s).toBe(false);
  });
});
