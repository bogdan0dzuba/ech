import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type AiKey, type AiKeyCheck, type Api, type Me } from "../api/types";
import { RequireAdmin, RequireAuth, SessionProvider } from "../auth/session";
import AdminApp from "./AdminApp";
import AiKeys from "./AiKeys";
import { aiKeyErrorText } from "./aiKeysModel";

const SECRET = "sk-TOPSECRET-9876abcd";
const FUTURE = () => new Date(Date.now() + 10 * 60_000).toISOString();

const k1: AiKey = {
  id: "k1",
  name: "Шлюз ИИ",
  base_url: "https://api-llm.beget.com/v1",
  model: "gpt-4o-mini",
  key_hint: "…a1b2",
  is_primary: true,
  status: "ok",
  check_error: null,
  checked_at: "2026-12-08T12:00:00Z",
  models_count: 5,
  model_found: true,
  updated_at: "2026-12-08T12:00:00Z",
  updated_by: "Иван",
};
const checkOk = (k: AiKey): AiKeyCheck => ({ item: { ...k, status: "ok", check_error: null, models_count: 3, model_found: true }, models: ["gpt-4o-mini", "gpt-4o", "deepseek-chat"] });

type Mocked = Record<"listAiKeys" | "createAiKey" | "updateAiKey" | "deleteAiKey" | "checkAiKey" | "startLogin" | "me", Mock>;
function makeApi(over: Record<string, unknown> = {}, items: AiKey[] = [k1], fresh: string | null = FUTURE()): Api & Mocked {
  return {
    getDraftRewrite: vi.fn().mockResolvedValue({ enabled: true, has_key: true, month_kop: 0, asks: 0, clients: 0, client_cap_kop: 30000, client_asks: 30 }),
    listAiKeys: vi.fn().mockResolvedValue({ items, fresh_until: fresh }),
    createAiKey: vi.fn(),
    updateAiKey: vi.fn(),
    deleteAiKey: vi.fn().mockResolvedValue(undefined),
    checkAiKey: vi.fn(),
    startLogin: vi.fn().mockResolvedValue("https://oauth.yandex.ru/authorize?x=1"),
    ...over,
  } as unknown as Api & Mocked;
}

async function show(api: Api, canEdit = true) {
  render(
    <ApiProvider api={api}>
      <MemoryRouter>
        <AiKeys canEdit={canEdit} />
      </MemoryRouter>
    </ApiProvider>,
  );
  await screen.findByRole("heading", { name: "Ключи ИИ" });
  await waitFor(() => expect(screen.queryByRole("status", { name: "Загружаем ключи" })).toBeNull());
}

const assign = vi.fn();
beforeEach(() => {
  assign.mockReset();
  Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });
});
afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
});

describe("экран «Ключи ИИ»", () => {
  it("пустой список: «Ключей пока нет» и форма, название по умолчанию", async () => {
    await show(makeApi({}, []));
    expect(screen.getByText("Ключей пока нет")).toBeTruthy();
    expect((screen.getByLabelText("Название") as HTMLInputElement).value).toBe("Шлюз ИИ");
    expect((screen.getByLabelText("Основной") as HTMLInputElement).checked).toBe(true);
    const key = screen.getByLabelText("Ключ") as HTMLInputElement;
    expect(key.type).toBe("password");
    expect(key.getAttribute("autocomplete")).toBe("new-password");
    expect(key.getAttribute("spellcheck")).toBe("false");
  });

  it("заголовок страницы просто название раздела: значка «Админ» и янтарной полосы нет", async () => {
    await show(makeApi());
    expect(screen.getByRole("heading", { name: "Ключи ИИ" }).closest(".page-head")?.textContent).not.toContain("Админ");
    expect(document.querySelector(".admin-badge, .admin-page")).toBeNull();
  });

  it("карточка короткая: только известное, статус одним словом", async () => {
    await show(makeApi({}, [k1, { ...k1, id: "k2", name: "Запасной", is_primary: false, status: "unchecked", checked_at: null, models_count: null, model_found: null, key_hint: "" }]));
    const a = within(screen.getByRole("article", { name: "Шлюз ИИ" }));
    expect(a.getByText("…a1b2")).toBeTruthy();
    expect(a.getByText("Основной")).toBeTruthy();
    expect(a.getByText("Ключ работает")).toBeTruthy();
    expect(a.queryByText("Проверка")).toBeNull(); // при «работает» строки с причиной нет
    const b = within(screen.getByRole("article", { name: "Запасной" }));
    expect(b.getByText("Не проверен")).toBeTruthy();
    expect(b.queryByText("Ключ")).toBeNull(); // маски нет: строки тоже нет
    const text = document.body.textContent ?? "";
    for (const gone of ["нет данных", "Моделей у шлюза", "Модель есть в списке шлюза", "маски нет", "Иван Петров"]) expect(text).not.toContain(gone);
  });

  it("ключ не подтвержден: короткая причина, подробности спрятаны в «Подробнее»", async () => {
    const k = { ...k1, model: "", status: "unverified" as const, check_error: "models_public", model_found: null, models_count: 628 };
    await show(makeApi({}, [k]));
    const a = within(screen.getByRole("article", { name: "Шлюз ИИ" }));
    expect(a.getByText("Не подтвержден")).toBeTruthy();
    const summary = a.getByText("Адрес работает, ключ проверится при первом запросе");
    const details = summary.closest("details") as HTMLDetailsElement;
    expect(details.open).toBe(false);
    expect(details.textContent).toContain("без ключа");
    expect(a.queryByText(/628/)).toBeNull();
  });

  it("модель не выбрана: кнопка «Выбрать модель» открывает форму и загружает список шлюза", async () => {
    const k = { ...k1, model: "", status: "unverified" as const, check_error: "models_public", model_found: null };
    const api = makeApi({}, [k]);
    api.checkAiKey.mockResolvedValue({ item: k, models: ["google/gemini-3.8-flash", "openai/gpt-5"] });
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Выбрать модель для «Шлюз ИИ»" }));
    await waitFor(() => expect(api.checkAiKey).toHaveBeenCalledWith("k1"));
    const input = await screen.findByLabelText("Модель");
    await waitFor(() => expect(document.getElementById(input.getAttribute("list") ?? "none")?.querySelectorAll("option")).toHaveLength(2));
    expect(screen.getByText(/например gemini/)).toBeTruthy();
  });

  it("пока открыта форма, «Выбрать модель» не показывается и введенное не теряется", async () => {
    const k = { ...k1, model: "" };
    await show(makeApi({}, [k]));
    await userEvent.click(screen.getByRole("button", { name: "Изменить «Шлюз ИИ»" }));
    await userEvent.type(screen.getByLabelText("Ключ"), SECRET);
    expect(screen.queryByRole("button", { name: "Выбрать модель для «Шлюз ИИ»" })).toBeNull();
    expect((screen.getByLabelText("Ключ") as HTMLInputElement).value).toBe(SECRET);
  });

  it("список моделей не получен: причина видна, а не молчаливая смена статуса", async () => {
    const k = { ...k1, model: "" };
    const api = makeApi({}, [k]);
    api.checkAiKey.mockResolvedValue({ item: { ...k, status: "failed", check_error: "unreachable" }, models: [] });
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Выбрать модель для «Шлюз ИИ»" }));
    await screen.findByText(/Список моделей «Шлюз ИИ» не получен: Шлюз недоступен/);
  });

  it("выбранной модели нет у шлюза: так и сказано рядом с моделью", async () => {
    await show(makeApi({}, [{ ...k1, model_found: false }]));
    expect(screen.getByText(/нет в списке шлюза/)).toBeTruthy();
  });

  it("после сохранения ключа его нет ни в DOM, ни в полях, ни в хранилищах, ни в консоли, ни в адресе", async () => {
    const log = vi.spyOn(console, "log").mockImplementation(() => {});
    const err = vi.spyOn(console, "error").mockImplementation(() => {});
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const saved: AiKey = { ...k1, id: "k9", name: "Шлюз ИИ", key_hint: "…abcd", status: "unchecked", checked_at: null, models_count: null, model_found: null };
    const api = makeApi({}, []);
    api.createAiKey.mockResolvedValue(saved);
    api.checkAiKey.mockResolvedValue(checkOk(saved));
    await show(api);
    await userEvent.type(screen.getByLabelText("Адрес API (base_url)"), "https://api-llm.beget.com/v1");
    await userEvent.type(screen.getByLabelText("Модель"), "gpt-4o-mini");
    await userEvent.type(screen.getByLabelText("Ключ"), SECRET);
    expect((screen.getByLabelText("Ключ") as HTMLInputElement).value).toBe(SECRET);
    await userEvent.click(screen.getByRole("button", { name: "Добавить и проверить" }));

    await waitFor(() => expect(api.checkAiKey).toHaveBeenCalledWith("k9"));
    expect(api.createAiKey).toHaveBeenCalledWith({ name: "Шлюз ИИ", base_url: "https://api-llm.beget.com/v1", model: "gpt-4o-mini", key: SECRET, is_primary: true });
    await screen.findByText("…abcd");
    await waitFor(() => expect(screen.getByRole("button", { name: "Проверить «Шлюз ИИ»" }).hasAttribute("disabled")).toBe(false));
    // ключ нигде не остался
    expect(document.body.innerHTML).not.toContain(SECRET);
    expect(document.body.innerHTML).not.toContain("TOPSECRET");
    for (const el of document.querySelectorAll("input")) expect((el as HTMLInputElement).value).not.toContain("TOPSECRET");
    expect(screen.queryByLabelText("Ключ")).toBeNull();
    expect(JSON.stringify({ ...localStorage })).not.toContain("TOPSECRET");
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("TOPSECRET");
    expect(window.location.href).not.toContain("TOPSECRET");
    for (const spy of [log, err, warn]) expect(JSON.stringify(spy.mock.calls)).not.toContain("TOPSECRET");
    // видна только маска
    expect(screen.getByText("…abcd")).toBeTruthy();
  });

  it("при замене ключа в изменении поле после сохранения снова пустое", async () => {
    const api = makeApi();
    api.updateAiKey.mockResolvedValue({ ...k1, key_hint: "…abcd" });
    api.checkAiKey.mockResolvedValue(checkOk(k1));
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Изменить «Шлюз ИИ»" }));
    const key = screen.getByLabelText("Ключ") as HTMLInputElement;
    expect(key.value).toBe("");
    expect(key.placeholder).toBe("оставьте пустым, чтобы не менять ключ");
    await userEvent.type(key, SECRET);
    await userEvent.click(screen.getByRole("button", { name: "Сохранить и проверить" }));
    await waitFor(() => expect(api.checkAiKey).toHaveBeenCalled());
    expect(api.updateAiKey).toHaveBeenCalledWith("k1", { key: SECRET });
    await waitFor(() => expect(screen.getByRole("button", { name: "Проверить «Шлюз ИИ»" }).hasAttribute("disabled")).toBe(false));
    expect(document.body.innerHTML).not.toContain("TOPSECRET");
    await userEvent.click(screen.getByRole("button", { name: "Изменить «Шлюз ИИ»" }));
    expect((screen.getByLabelText("Ключ") as HTMLInputElement).value).toBe("");
  });

  it("смена адреса без ключа не отправляется и показывает подсказку", async () => {
    const api = makeApi();
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Изменить «Шлюз ИИ»" }));
    const url = screen.getByLabelText("Адрес API (base_url)");
    await userEvent.clear(url);
    await userEvent.type(url, "https://other-gateway.example.com/v1");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить и проверить" }));
    expect(api.updateAiKey).not.toHaveBeenCalled();
    expect(screen.getByText(/вставьте ключ заново/)).toBeTruthy();
    // с ключом уходит
    api.updateAiKey.mockResolvedValue({ ...k1, base_url: "https://other-gateway.example.com/v1" });
    api.checkAiKey.mockResolvedValue(checkOk(k1));
    await userEvent.type(screen.getByLabelText("Ключ"), SECRET);
    await userEvent.click(screen.getByRole("button", { name: "Сохранить и проверить" }));
    await waitFor(() => expect(api.updateAiKey).toHaveBeenCalledWith("k1", { base_url: "https://other-gateway.example.com/v1", key: SECRET }));
  });

  it("если ничего не изменили, запрос не уходит", async () => {
    const api = makeApi();
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Изменить «Шлюз ИИ»" }));
    await userEvent.click(screen.getByRole("button", { name: "Сохранить и проверить" }));
    expect(api.updateAiKey).not.toHaveBeenCalled();
    expect(screen.getByText("Ничего не изменено.")).toBeTruthy();
  });

  it("reauth_required на сохранении: плашка с полем кода, код открывает изменения без нового входа", async () => {
    const totpVerify = vi.fn().mockResolvedValue({ method: "totp", fresh_until: FUTURE(), recovery_left: 10 });
    const api = makeApi({ totpVerify });
    api.updateAiKey.mockRejectedValue(new ApiRequestError("reauth_required", 403));
    await show(api);
    expect(screen.queryByLabelText("Код из приложения")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Изменить «Шлюз ИИ»" }));
    await userEvent.type(screen.getByLabelText("Модель"), "-2");
    await userEvent.click(screen.getByRole("button", { name: "Сохранить и проверить" }));
    await screen.findByText("Для изменения ключей подтвердите вход кодом из приложения.");
    await userEvent.type(screen.getByLabelText("Код из приложения"), "123 456");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
    await waitFor(() => expect(totpVerify).toHaveBeenCalledWith("123456"));
    await waitFor(() => expect(screen.queryByText("Для изменения ключей подтвердите вход кодом из приложения.")).toBeNull());
    expect(assign).not.toHaveBeenCalled();
  });

  it("fresh_until пуст: плашка с полем кода сразу", async () => {
    await show(makeApi({}, [k1], null));
    expect(screen.getByText("Для изменения ключей подтвердите вход кодом из приложения.")).toBeTruthy();
    expect(screen.getByLabelText("Код из приложения")).toBeTruthy();
  });

  it("неверный код: понятный текст с числом попыток, плашка остается", async () => {
    const totpVerify = vi.fn().mockRejectedValue(new ApiRequestError("bad_code", 400, { attempts_left: 3 }));
    await show(makeApi({ totpVerify }, [k1], null));
    await userEvent.type(screen.getByLabelText("Код из приложения"), "000000");
    await userEvent.click(screen.getByRole("button", { name: "Подтвердить" }));
    expect(await screen.findByText("Код не подошел. Осталось 3 попытки до блокировки на 15 минут.")).toBeTruthy();
    expect(document.body.textContent).not.toContain("bad_code");
  });

  it("ошибка проверки шлюза выводится по-русски, а не кодом", async () => {
    const api = makeApi();
    api.checkAiKey.mockResolvedValue({ item: { ...k1, status: "failed", check_error: "unauthorized", model_found: null, models_count: null }, models: [] });
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Проверить «Шлюз ИИ»" }));
    await screen.findByText("Шлюз отклонил ключ");
    expect(screen.getByText("Ошибка")).toBeTruthy();
    expect(screen.queryByText(/не прошла/)).toBeNull(); // без плашки, повторяющей статус
    expect(document.body.textContent).not.toMatch(/\bunauthorized\b/);
  });

  it("ключ уже сохранен, а проверить не удалось (429): сказано и про сохранение, и про 10 секунд", async () => {
    const saved = { ...k1, id: "k9", status: "unchecked" as const };
    const api = makeApi({}, []);
    api.createAiKey.mockResolvedValue(saved);
    api.checkAiKey.mockRejectedValue(new ApiRequestError("rate_limited", 429));
    await show(api);
    await userEvent.type(screen.getByLabelText("Адрес API (base_url)"), "https://api-llm.beget.com/v1");
    await userEvent.type(screen.getByLabelText("Модель"), "m");
    await userEvent.type(screen.getByLabelText("Ключ"), SECRET);
    await userEvent.click(screen.getByRole("button", { name: "Добавить и проверить" }));
    await screen.findByText(/Ключ сохранен, но проверить его не удалось/);
    expect(screen.getByText(/не чаще раза в 10 секунд/)).toBeTruthy();
  });

  it("список моделей после проверки подсказывает модель при изменении", async () => {
    const api = makeApi();
    api.checkAiKey.mockResolvedValue(checkOk(k1));
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Проверить «Шлюз ИИ»" }));
    await waitFor(() => expect(api.checkAiKey).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByRole("button", { name: "Проверить «Шлюз ИИ»" }).hasAttribute("disabled")).toBe(false));
    await userEvent.click(screen.getByRole("button", { name: "Изменить «Шлюз ИИ»" }));
    const input = screen.getByLabelText("Модель");
    const list = document.getElementById(input.getAttribute("list") ?? "none");
    expect(list?.querySelectorAll("option")).toHaveLength(3);
  });

  it("удаление просит подтверждение в интерфейсе, без window.confirm", async () => {
    const confirm = vi.spyOn(window, "confirm");
    const api = makeApi();
    await show(api);
    await userEvent.click(screen.getByRole("button", { name: "Удалить «Шлюз ИИ»" }));
    expect(api.deleteAiKey).not.toHaveBeenCalled();
    expect(screen.getByText(/Удалить ключ «Шлюз ИИ»\?/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Да, удалить" }));
    await waitFor(() => expect(api.deleteAiKey).toHaveBeenCalledWith("k1"));
    expect(confirm).not.toHaveBeenCalled();
  });

  it("403 admin_only от сервера: «Раздел только для администраторов»", async () => {
    const api = makeApi({ listAiKeys: vi.fn().mockRejectedValue(new ApiRequestError("admin_only", 403)) });
    render(
      <ApiProvider api={api}>
        <AiKeys />
      </ApiProvider>,
    );
    await screen.findByText("Раздел только для администраторов");
  });

  it("503 storage_unavailable: понятный текст про ключ шифрования", async () => {
    const api = makeApi({ listAiKeys: vi.fn().mockRejectedValue(new ApiRequestError("storage_unavailable", 503)) });
    render(
      <ApiProvider api={api}>
        <AiKeys />
      </ApiProvider>,
    );
    await screen.findByText(/ключ шифрования/);
  });
});

describe("экран «Ключи ИИ» для обычного админа", () => {
  it("видны карточка и «Проверить», кнопок добавления, изменения и удаления нет, есть подпись", async () => {
    await show(makeApi(), false);
    expect(screen.getByText("Менять ключи может только суперадмин.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Проверить «Шлюз ИИ»" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Изменить/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Удалить/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Добавить ключ" })).toBeNull();
    expect(screen.queryByLabelText("Ключ")).toBeNull();
    expect(screen.getByText("…a1b2")).toBeTruthy();
  });

  it("пустой список: формы добавления нет", async () => {
    await show(makeApi({}, []), false);
    expect(screen.getByText("Ключей пока нет")).toBeTruthy();
    expect(screen.queryByLabelText("Ключ")).toBeNull();
    expect(screen.queryByRole("button", { name: /Добавить/ })).toBeNull();
  });

  it("без свежего входа плашки про вход нет: админу менять нечего", async () => {
    await show(makeApi({}, [k1], null), false);
    expect(screen.queryByRole("button", { name: "Войти заново" })).toBeNull();
  });

  it("«Проверить» работает", async () => {
    const api = makeApi();
    api.checkAiKey.mockResolvedValue(checkOk(k1));
    await show(api, false);
    await userEvent.click(screen.getByRole("button", { name: "Проверить «Шлюз ИИ»" }));
    await waitFor(() => expect(api.checkAiKey).toHaveBeenCalledWith("k1"));
    await waitFor(() => expect(screen.getByRole("button", { name: "Проверить «Шлюз ИИ»" }).hasAttribute("disabled")).toBe(false));
    expect(screen.queryByRole("button", { name: /Выбрать модель/ })).toBeNull(); // выбирать модель может только суперадмин
  });

  it("маршрут: админ получает экран без кнопок изменения, суперадмин с ними", async () => {
    for (const [role, edit] of [
      ["admin", false],
      ["super_admin", true],
    ] as const) {
      const api = makeApi({ me: vi.fn().mockResolvedValue({ user: { id: "u", display_name: "И", yandex_login: "i" }, client: { id: "c", name: "К", slug: "k" }, platform_role: role, membership_role: "owner", admin_sections: role === "admin" ? ["ai_keys"] : [], connections: [], site: null }) });
      const { unmount } = render(
        <ApiProvider api={api}>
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
      await screen.findByText("Шлюз ИИ");
      expect(screen.queryByRole("button", { name: "Изменить «Шлюз ИИ»" }) !== null).toBe(edit);
      unmount();
    }
  });

  it("super_admin_only на сохранении объяснен по-русски", () => {
    expect(aiKeyErrorText(new ApiRequestError("super_admin_only", 403))).toBe("Менять ключи может только суперадмин.");
  });

  it("section_closed от сервера: «Суперадмин не открыл вам этот раздел.» в тексте и экран «Раздел закрыт»", async () => {
    expect(aiKeyErrorText(new ApiRequestError("section_closed", 403))).toBe("Суперадмин не открыл вам этот раздел.");
    const api = makeApi({ listAiKeys: vi.fn().mockRejectedValue(new ApiRequestError("section_closed", 403)) });
    render(
      <ApiProvider api={api}>
        <AiKeys canEdit={false} />
      </ApiProvider>,
    );
    await screen.findByText("Раздел закрыт");
  });
});

describe("маршрут админки", () => {
  const me = (role: Me["platform_role"]): Me => ({
    user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
    client: { id: "c", name: "К", slug: "k" },
    platform_role: role,
    membership_role: "owner",
    admin_sections: [],
    connections: [],
    site: null,
  });
  async function route(role: Me["platform_role"]) {
    const api = makeApi({ me: vi.fn().mockResolvedValue(me(role)) });
    render(
      <ApiProvider api={api}>
        <SessionProvider>
          <MemoryRouter initialEntries={["/admin/ai-keys"]}>
            <Routes>
              <Route element={<RequireAuth />}>
                <Route index element={<div>Главная кабинета</div>} />
                <Route path="admin/*" element={<RequireAdmin />}>
                  <Route path="*" element={<AdminApp />} />
                </Route>
              </Route>
            </Routes>
          </MemoryRouter>
        </SessionProvider>
      </ApiProvider>,
    );
    return api;
  }
  it("клиент без роли уходит на главную и не грузит ключи", async () => {
    const api = await route("client");
    await screen.findByText("Главная кабинета");
    expect(api.listAiKeys).not.toHaveBeenCalled();
  });
  it("админ видит экран ключей", async () => {
    const api = await route("super_admin");
    await screen.findByText("Шлюз ИИ");
    expect(api.listAiKeys).toHaveBeenCalled();
  });
});
