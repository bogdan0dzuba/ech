import { describe, expect, it, vi } from "vitest";
import type { Api, Site, SiteProbe } from "./api/types";
import { loadProbe } from "./loadProbe";

const site = (engine: string) => ({ url: "https://tero.tilda.ws", engine }) as unknown as Site;
const probe = (engine: string | null, minutes = 0, url = "https://tero.tilda.ws") =>
  ({ url, status: "ok", engine, checked_at: new Date(Date.now() - minutes * 60_000).toISOString() }) as unknown as SiteProbe;

async function run(last: SiteProbe | null | Error, s: Site | null, canRun = true, fresh: SiteProbe | Error = probe("tilda")) {
  const getProbe = vi.fn(async () => { if (last instanceof Error) throw last; return last; });
  const probeSite = vi.fn(async () => { if (fresh instanceof Error) throw fresh; return fresh; });
  const shown: (string | null)[] = [], looking: boolean[] = [];
  await loadProbe({ getProbe, probeSite } as unknown as Api, s, canRun, (p) => shown.push(p.engine), (on) => looking.push(on));
  return { probeSite, shown, looking };
}

describe("проба сайта там, где нужен движок", () => {
  it("сайт еще не смотрели: смотрим сами и отдаем движок", async () => {
    const r = await run(null, site("unknown"));
    expect(r.probeSite).toHaveBeenCalledWith("https://tero.tilda.ws");
    expect([r.shown, r.looking]).toEqual([["tilda"], [true, false]]);
  });

  it("прежняя проба без движка: повторяем только устаревшую или чужую", async () => {
    expect((await run(probe(null, 30), site("unknown"))).shown).toEqual([null, "tilda"]);
    expect((await run(probe("static", 1, "https://other.ru"), site("unknown"))).probeSite).toHaveBeenCalled();
    expect((await run(probe(null, 1), site("unknown"))).probeSite).not.toHaveBeenCalled();
    expect((await run(probe("tilda", 999), site("unknown"))).probeSite).not.toHaveBeenCalled();
  });

  it("движок выбран, прав нет, сайта нет или чтение не удалось: сайт не трогаем", async () => {
    for (const r of [await run(null, site("bitrix")), await run(null, site("unknown"), false), await run(null, null), await run(new Error("сеть"), site("unknown"))])
      expect(r.probeSite).not.toHaveBeenCalled();
  });

  it("ушли с экрана и вернулись, пока проба идет: ждем ее, вторую не запускаем", async () => {
    let done = (_: SiteProbe) => {};
    const probeSite = vi.fn(() => new Promise<SiteProbe>((resolve) => { done = resolve; }));
    const api = { getProbe: vi.fn(async () => null), probeSite } as unknown as Api;
    const shown: (string | null)[] = [];
    const both = [1, 2].map(() => loadProbe(api, site("unknown"), true, (p) => shown.push(p.engine)));
    await vi.waitFor(() => expect(probeSite).toHaveBeenCalled());
    done(probe("tilda"));
    await Promise.all(both);
    expect(probeSite).toHaveBeenCalledTimes(1);
    expect(shown).toEqual(["tilda", "tilda"]);
  });

  it("проба не удалась: прежняя остается, ожидание снято", async () => {
    const r = await run(probe(null, 30), site("unknown"), true, new Error("rate_limited"));
    expect([r.shown, r.looking]).toEqual([[null], [true, false]]);
  });
});
