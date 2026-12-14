import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { normalizeMe, normalizeTotpSetup } from "../api/client";
import { ApiRequestError, type AdminMfa, type Api, type Me, type TotpState } from "../api/types";
import { RequireAdmin, RequireAuth, SessionProvider } from "../auth/session";
import Layout from "../screens/Layout";
import AdminApp from "./AdminApp";
import { Security } from "./Totp";

// Второй фактор админа (Issue #64): экран подключения, ввод кода, «Защита входа». Решение всегда у сервера.

const FUTURE = () => new Date(Date.now() + 10 * 60_000).toISOString();
const SECRET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";

const me = (mfa: AdminMfa | null, role: Me["platform_role"] = "super_admin"): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "К", slug: "k" },
  platform_role: role,
  membership_role: "owner",
  admin_sections: ["ai_keys"],
  connections: [],
  site: null,
  admin_mfa: mfa,
});

const state = (over: Partial<TotpState> = {}): TotpState => ({
  enrolled: false,
  session_verified: false,
  fresh_until: null,
  setup_allowed: true,
  confirmed_at: null,
  recovery_left: 0,
  locked_until: null,
  blocked: false,
  ...over,
});

function openAdmin(api: Record<string, unknown>) {
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/admin/ai-keys"]}>
          <Routes>
            <Route element={<RequireAuth />}>
              <Route path="admin/*" element={<RequireAdmin />}>
                <Route path="*" element={<AdminApp />} />
              </Route>
            </Route>
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
}

const assign = vi.fn();
beforeEach(() => {
  assign.mockReset();
  Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
});
afterEach(() => vi.restoreAllMocks());

describe("вход в админку: код в новой сессии", () => {
  it("admin_mfa verify: вместо разделов поле кода, данных разделов не запрашиваем, после кода админка", async () => {
    const meFn = vi.fn().mockResolvedValueOnce(me("verify")).mockResolvedValue(me("ok"));
    const totpVerify = vi.fn().mockResolvedValue({ method: "totp", fresh_until: FUTURE(), recovery_left: 10 });
    const listAiKeys = vi.fn().mockResolvedValue({ items: [], fresh_until: FUTURE() });
    openAdmin({ me: meFn, totpVerify, listAiKeys, getNotifyBot: vi.fn() });
    await screen.findByRole("heading", { name: "Введите код из приложения" });
    expect(listAiKeys).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText("Код из приложения или код восстановления"), "123 456");
    await userEvent.click(screen.getByRole("button", { name: "Войти в админку" }));
    await waitFor(() => expect(totpVerify).toHaveBeenCalledWith("123456"));
    await waitFor(() => expect(listAiKeys).toHaveBeenCalled());
  });

  it("код восстановления с дефисом передается без дефиса", async () => {
    const totpVerify = vi.fn().mockResolvedValue({ method: "recovery", fresh_until: FUTURE(), recovery_left: 9 });
    openAdmin({ me: vi.fn().mockResolvedValue(me("verify")), totpVerify });
    await userEvent.type(await screen.findByLabelText("Код из приложения или код восстановления"), "abcde-fghjk");
    await userEvent.click(screen.getByRole("button", { name: "Войти в админку" }));
    await waitFor(() => expect(totpVerify).toHaveBeenCalledWith("abcdefghjk"));
  });

  it("блокировка: текст с временем ожидания, кода ошибки на экране нет", async () => {
    const totpVerify = vi.fn().mockRejectedValue(new ApiRequestError("locked", 429, { retry_after: 600 }));
    openAdmin({ me: vi.fn().mockResolvedValue(me("verify")), totpVerify });
    await userEvent.type(await screen.findByLabelText("Код из приложения или код восстановления"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Войти в админку" }));
    expect(await screen.findByText("Слишком много неверных кодов. Ввод закрыт, повторите через 10 минут.")).toBeTruthy();
    expect(document.body.textContent).not.toContain("locked");
  });
});

describe("кабинет админа целиком", () => {
  it("без кода клиентские экраны не открываются: вместо них ввод кода (решение 81)", async () => {
    render(
      <ApiProvider api={{ me: vi.fn().mockResolvedValue(me("verify")), totpVerify: vi.fn() } as unknown as Api}>
        <SessionProvider>
          <MemoryRouter initialEntries={["/brief"]}>
            <Routes>
              <Route element={<RequireAuth />}>
                <Route element={<Layout />}>
                  <Route path="brief" element={<span>экран брифа</span>} />
                </Route>
              </Route>
            </Routes>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    await screen.findByRole("heading", { name: "Введите код из приложения" });
    expect(screen.queryByText("экран брифа")).toBeNull();
  });

  it("клиенту экран кода не показывается", async () => {
    render(
      <ApiProvider api={{ me: vi.fn().mockResolvedValue(me(null, "client")) } as unknown as Api}>
        <SessionProvider>
          <MemoryRouter initialEntries={["/brief"]}>
            <Routes>
              <Route element={<RequireAuth />}>
                <Route element={<Layout />}>
                  <Route path="brief" element={<span>экран брифа</span>} />
                </Route>
              </Route>
            </Routes>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    expect(await screen.findByText("экран брифа")).toBeTruthy();
  });
});

describe("подключение приложения", () => {
  it("QR и ключ, код из приложения, коды восстановления один раз, затем админка", async () => {
    const meFn = vi.fn().mockResolvedValueOnce(me("setup")).mockResolvedValue(me("ok"));
    const totpSetup = vi.fn().mockResolvedValue({ secret: SECRET, otpauth_uri: `otpauth://totp/Echo%20AI%3Aadm?secret=${SECRET}`, qr_svg: '<svg xmlns="http://www.w3.org/2000/svg"></svg>', expires_in: 900 });
    const totpConfirm = vi.fn().mockResolvedValue(["abcde-fghjk", "mnpqr-stuvw"]);
    const listAiKeys = vi.fn().mockResolvedValue({ items: [], fresh_until: FUTURE() });
    openAdmin({ me: meFn, totpState: vi.fn().mockResolvedValue(state()), totpSetup, totpConfirm, listAiKeys, getNotifyBot: vi.fn() });
    await screen.findByRole("heading", { name: "Подключите приложение для кодов" });
    await userEvent.click(screen.getByRole("button", { name: "Начать подключение" }));
    const img = await screen.findByAltText("QR-код для приложения с кодами");
    expect(img.getAttribute("src")).toMatch(/^data:image\/svg\+xml/);
    expect(screen.getByLabelText("Ключ для ручного ввода").textContent).toBe("ABCD EFGH IJKL MNOP QRST UVWX YZ23 4567");
    await userEvent.type(screen.getByLabelText("Код из нового приложения"), "654321");
    await userEvent.click(screen.getByRole("button", { name: "Подключить" }));
    await waitFor(() => expect(totpConfirm).toHaveBeenCalledWith("654321"));
    expect(await screen.findByText("abcde-fghjk")).toBeTruthy();
    expect(listAiKeys).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Коды сохранены" }));
    await waitFor(() => expect(listAiKeys).toHaveBeenCalled());
  });

  it("окно после входа прошло: подключить нельзя, кнопка входа ведет в Яндекс", async () => {
    const totpSetup = vi.fn();
    openAdmin({ me: vi.fn().mockResolvedValue(me("setup")), totpState: vi.fn().mockResolvedValue(state({ setup_allowed: false })), totpSetup, startLogin: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?x=1") });
    await screen.findByText(/только в первые 10 минут после входа/);
    expect(screen.queryByRole("button", { name: "Начать подключение" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Войти заново" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://oauth.yandex.ru/authorize?x=1"));
    expect(totpSetup).not.toHaveBeenCalled();
  });

  it("время подключения вышло: снова кнопка начала", async () => {
    const totpSetup = vi.fn().mockResolvedValue({ secret: SECRET, otpauth_uri: `otpauth://totp/x?secret=${SECRET}`, qr_svg: "", expires_in: 900 });
    const totpConfirm = vi.fn().mockRejectedValue(new ApiRequestError("setup_expired", 409));
    openAdmin({ me: vi.fn().mockResolvedValue(me("setup")), totpState: vi.fn().mockResolvedValue(state()), totpSetup, totpConfirm });
    await userEvent.click(await screen.findByRole("button", { name: "Начать подключение" }));
    await userEvent.type(await screen.findByLabelText("Код из нового приложения"), "654321");
    await userEvent.click(screen.getByRole("button", { name: "Подключить" }));
    expect(await screen.findByRole("button", { name: "Начать подключение" })).toBeTruthy();
  });
});

describe("«Защита входа»", () => {
  function showSecurity(api: Record<string, unknown>) {
    render(
      <ApiProvider api={api as unknown as Api}>
        <Security />
      </ApiProvider>,
    );
  }

  it("без свежего кода кнопки изменений закрыты и есть поле кода", async () => {
    showSecurity({ totpState: vi.fn().mockResolvedValue(state({ enrolled: true, session_verified: true, recovery_left: 2, confirmed_at: "2026-12-14T08:00:00Z" })) });
    await screen.findByText(/Осталось кодов восстановления/);
    expect((screen.getByRole("button", { name: "Новые коды восстановления" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Сменить приложение" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByLabelText("Код из приложения")).toBeTruthy();
    expect(screen.getByText("Кодов восстановления мало. Выпустите новый набор.")).toBeTruthy();
  });

  it("со свежим кодом: новый набор кодов показывается один раз", async () => {
    const totpRecovery = vi.fn().mockResolvedValue(["aaaaa-bbbbb"]);
    showSecurity({ totpState: vi.fn().mockResolvedValue(state({ enrolled: true, session_verified: true, recovery_left: 10, fresh_until: FUTURE() })), totpRecovery });
    await userEvent.click(await screen.findByRole("button", { name: "Новые коды восстановления" }));
    expect(await screen.findByText("aaaaa-bbbbb")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Готово" }));
    await waitFor(() => expect(screen.queryByText("aaaaa-bbbbb")).toBeNull());
  });
});

describe("разбор ответов сервера", () => {
  it("admin_mfa: незнакомое значение не превращается в ok", () => {
    const base = { user: { id: "u", display_name: "И" }, client: { id: "c", name: "К", slug: "k" }, platform_role: "admin" };
    expect(normalizeMe({ ...base, admin_mfa: "ok" }).admin_mfa).toBe("ok");
    expect(normalizeMe({ ...base, admin_mfa: "weird" }).admin_mfa).toBe("verify");
    expect(normalizeMe({ ...base }).admin_mfa).toBeNull();
  });

  it("секрет не той формы или чужая схема адреса: ответ отвергается", () => {
    expect(() => normalizeTotpSetup({ secret: "abc", otpauth_uri: "otpauth://totp/x", qr_svg: "" })).toThrow();
    expect(() => normalizeTotpSetup({ secret: SECRET, otpauth_uri: "https://evil.example/", qr_svg: "" })).toThrow();
    expect(normalizeTotpSetup({ secret: SECRET, otpauth_uri: "otpauth://totp/x", qr_svg: "<img onerror=1>" }).qr_svg).toBe("");
  });
});
