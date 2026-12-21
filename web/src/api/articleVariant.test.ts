import { describe, expect, it, vi } from "vitest";
import { createHttpApi } from "./client";

describe("решение по анонсу", () => {
  it("передает версии статьи и варианта в адресный запрос", async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ id: "a/b" }), { status: 200, headers: { "Content-Type": "application/json" } }));
    const api = createHttpApi("https://api.test", fetcher as unknown as typeof fetch);
    const decision = { decision: "decline" as const, content_sha256: "variant", article_sha256: "article" };
    expect(await api.decideArticleVariant("a/b", "tg/x", decision)).toEqual({ id: "a/b" });
    const [url, init] = fetcher.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("https://api.test/api/articles/a%2Fb/variants/tg%2Fx/decision");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual(decision);
  });
});
