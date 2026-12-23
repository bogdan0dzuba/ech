import { describe, expect, it } from "vitest";
import { APP_AUTO_MERGE_VERSION, APP_CONSENT_VERSION, AUTO_MERGE_VERSION } from "../repoAccess";
import { createMockApi } from "./mock";

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k), clear: () => m.clear(), key: () => null, length: 0 } as Storage;
}
const open = async (query = "") => {
  const api = createMockApi(memoryStorage(), `?mock=connected&mock_login=1&mock_repo=none${query}`);
  await api.me();
  return api;
};

/** Демо отвечает формой сервера (приложение GitHub): иначе демо и e2e врали бы про контракт. */
describe("демо-API приложения GitHub", () => {
  it("по умолчанию приложение предлагается; ?mock_github=0 выключает (503 not_configured, кнопки нет)", async () => {
    const on = await open();
    expect(await on.getRepoAccess()).toMatchObject({ app_available: true, app_consent_version: APP_CONSENT_VERSION, method: null });
    const off = await open("&mock_github=0");
    expect((await off.getRepoAccess()).app_available).toBe(false);
    await expect(off.startGithubApp("install", APP_CONSENT_VERSION)).rejects.toMatchObject({ code: "not_configured", status: 503 });
  });

  it("установка: возврат ?connected=github, доступ через приложение без маски и срока; старая версия текста отвергается", async () => {
    const api = await open();
    await expect(api.startGithubApp("install", "2000-01-01.1")).rejects.toMatchObject({ code: "consent_outdated" });
    const { url } = await api.startGithubApp("install", APP_CONSENT_VERSION);
    expect(url).toMatch(/\/\?connected=github$/);
    expect(await api.getRepoAccess()).toMatchObject({ status: "no_format", method: "app", token_mask: null, expires_at: null });
  });

  it("автослияние и согласие у приложения ждут свою версию, у токена свою", async () => {
    const api = await open();
    await api.startGithubApp("authorize", APP_CONSENT_VERSION);
    expect((await api.getRepoAccess()).auto_merge).toBe(true); // согласие входит в подключение
    await api.setRepoAutoMerge(false);
    await api.startGithubApp("authorize", APP_CONSENT_VERSION);
    expect((await api.getRepoAccess()).auto_merge).toBe(false); // выключенное то же подключение не включает
    await expect(api.setRepoAutoMerge(true, AUTO_MERGE_VERSION)).rejects.toMatchObject({ code: "consent_outdated" });
    expect((await api.setRepoAutoMerge(true, APP_AUTO_MERGE_VERSION)).auto_merge).toBe(true);
  });

  it("несколько репозиториев: ?connected=github&choose=1, выбор из списка, чужой номер это 404 no_choice", async () => {
    const api = await open("&mock_github=choose");
    expect((await api.startGithubApp("install", APP_CONSENT_VERSION)).url).toMatch(/connected=github&choose=1$/);
    const { items } = await api.getGithubAppChoices();
    expect(items.length).toBeGreaterThan(1);
    await expect(api.chooseGithubAppRepo(999, 999)).rejects.toMatchObject({ code: "no_choice", status: 404 });
    const saved = await api.chooseGithubAppRepo(items[1].installation_id, items[1].repository_id);
    expect(saved).toMatchObject({ method: "app", repo: items[1].repo });
  });

  it("отказ: возврат с connect_error=denied&provider=github; без выбора список это 404", async () => {
    const api = await open("&mock_github=denied");
    expect((await api.startGithubApp("install", APP_CONSENT_VERSION)).url).toMatch(/connect_error=denied&provider=github$/);
    await expect((await open()).getGithubAppChoices()).rejects.toMatchObject({ code: "no_choice" });
  });

  it("отключение приложения: ничего не отзывается, страница приложения отдается", async () => {
    const api = await open();
    await api.startGithubApp("install", APP_CONSENT_VERSION);
    expect(await api.disconnectRepoAccess()).toEqual({ remote_revoked: false, method: "app", app_page: "https://github.com/apps/echo-ai-clients" });
    expect((await api.getRepoAccess()).status).toBe("none");
  });

  it("?mock_repo=app: готовая строка приложения", async () => {
    const api = createMockApi(memoryStorage(), "?mock=connected&mock_login=1&mock_repo=app");
    await api.me();
    expect(await api.getRepoAccess()).toMatchObject({ status: "active", method: "app", token_mask: null, expires_at: null, consent_version: APP_CONSENT_VERSION });
  });
});
