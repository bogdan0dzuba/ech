import { describe, expect, it, vi } from "vitest";
import { createHttpApi, isThreadsUrl } from "./client";

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

describe("API Threads", () => {
  it("разрешает только официальный адрес OAuth", () => {
    expect(isThreadsUrl("https://threads.com/oauth/authorize?state=123")).toBe(true);
    for (const url of ["http://threads.com/oauth/authorize", "https://threads.com.evil.test/oauth/authorize", "https://threads.com@evil.test/oauth/authorize", "https://user@threads.com/oauth/authorize", "https://threads.com/other", "javascript:alert(1)", "/oauth/authorize"]) {
      expect(isThreadsUrl(url)).toBe(false);
    }
  });

  it("использует методы подключения и отклоняет чужой адрес", async () => {
    const fetcher = vi.fn()
      .mockResolvedValueOnce(json({ available: true, connected: false, status: "disconnected", username: null }))
      .mockResolvedValueOnce(json({ url: "https://threads.com/oauth/authorize?state=1" }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(json({ url: "https://evil.test/oauth/authorize" }));
    const api = createHttpApi("https://api.test", fetcher as unknown as typeof fetch);
    expect((await api.getThreadsConnection()).status).toBe("disconnected");
    expect(await api.startThreadsConnect()).toBe("https://threads.com/oauth/authorize?state=1");
    await api.disconnectThreads();
    await expect(api.startThreadsConnect()).rejects.toMatchObject({ code: "bad_login_url" });
    expect(fetcher.mock.calls.slice(0, 3).map(([url, init]) => [url, init.method])).toEqual([
      ["https://api.test/api/connections/threads", "GET"],
      ["https://api.test/api/connections/threads/start", "POST"],
      ["https://api.test/api/connections/threads", "DELETE"],
    ]);
  });
});
