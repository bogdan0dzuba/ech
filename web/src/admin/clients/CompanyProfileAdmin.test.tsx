import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../../api/context";
import { demoAdminFacts, demoCompanyProfile } from "../../api/mockCompanyProfile";
import { ApiRequestError, type AdminCompanyProfile, type Api } from "../../api/types";
import { CompanyProfileAdmin } from "./CompanyProfileAdmin";

const withApi = (get: Api["getAdminCompanyProfile"]) =>
  render(
    <ApiProvider api={{ getAdminCompanyProfile: get } as unknown as Api}>
      <CompanyProfileAdmin id="c2" />
    </ApiProvider>,
  );

describe("админка, раздел «О компании» (решение 935, раздел 6.6)", () => {
  it("факты последнего запуска с цитатой, страницей и правилом; указатель на облачный бриф; хеш до и после подтверждения", async () => {
    const profile = demoCompanyProfile("ready");
    const d: AdminCompanyProfile = { profile, runs: [], dropped: {}, confirms: [{ confirmed_at: "2026-12-18T10:00:00Z", fields: ["services"], brief_sha_before: "a1b2c3d", brief_sha_after: "d4e5f6a" }], changes: [], facts: demoAdminFacts(profile) };
    withApi(vi.fn().mockResolvedValue(d));
    const sum = await screen.findByText(/Факты последнего запуска: \d+/);
    await userEvent.click(sum);
    const list = screen.getByRole("list", { name: "Факты последнего запуска" });
    const first = within(list).getAllByRole("listitem")[0];
    expect(first.textContent).toMatch(/Цитата: «.+»\. Страница «.+» \(\/uslugi\), правило heading_list/);
    expect(screen.getByText(/«Действия», «Техническое», строка «Сведения о компании»/)).toBeTruthy();
    expect(screen.getByText(/a1b2c3d/).closest("li")!.textContent).toMatch(/Услуги и товары.*a1b2c3d.*d4e5f6a/);
  });

  it("выключатель: 200 с enabled false (сервер П2) называет прежнюю анкету", async () => {
    const profile = { ...demoCompanyProfile("ready"), enabled: false };
    withApi(vi.fn().mockResolvedValue({ profile, runs: [], dropped: {}, confirms: [], changes: [], facts: [] }));
    expect(await screen.findByText(/прежняя анкета/)).toBeTruthy();
    expect(screen.queryByText(/Запуски изучения сайта/)).toBeNull();
  });

  it("выключатель: 404 feature_off называет прежнюю анкету", async () => {
    withApi(vi.fn().mockRejectedValue(new ApiRequestError("feature_off", 404)));
    expect(await screen.findByText(/прежняя анкета/)).toBeTruthy();
  });
});

describe("разбор ответа админки (решение 967): поля клиента плюс admin {...}", () => {
  it("профиль сверху, запуски, факты с quotes, журнал с хешами, решенные предложения не показываются", async () => {
    const { normalizeAdminCompanyProfile } = await import("../../api/companyProfile");
    const raw = {
      ...demoCompanyProfile("ready"),
      admin: {
        runs: [{ id: "r1", host: "ventprom.example", trigger: "start", status: "done", reason: null, reason_text: null, pages_read: 3, pages_planned: 5, facts: 2, extractor_version: "1", started_at: "2026-12-18T10:00:00Z", finished_at: null }],
        facts: [{ field: "services", kind: "service", value: "Монтаж", quotes: ["монтаж вентиляции", "под ключ"], page_path: "/uslugi", page_title: "Услуги", rule: "heading_list", sensitive: false }],
        confirms: [{ confirmed_at: "2026-12-18T11:00:00Z", fields: ["services"], brief_sha_before: null, brief_sha_after: "abc" }],
        changes: [
          { id: "c1", field: "services", action: "add", item_id: null, old_text: null, new_text: "А", sources: [], status: "pending", decided_at: null },
          { id: "c2", field: "services", action: "add", item_id: null, old_text: null, new_text: "Б", sources: [], status: "accepted", decided_at: "2026-12-18T12:00:00Z" },
        ],
        brief_public: { sha: "abc" },
      },
    };
    const d = normalizeAdminCompanyProfile(raw);
    expect(d.profile.fields.length).toBeGreaterThan(0);
    expect(d.runs[0]).toMatchObject({ status: "done", host: "ventprom.example", pages_read: 3 });
    expect(d.runs[0].extractor_version).toBe("1");
    const runs = [3, 0, -1, null, 2.7, "0", "2", undefined].map((extractor_version) => ({ extractor_version }));
    const versions = normalizeAdminCompanyProfile({ ...raw, admin: { runs } }).runs.map((r) => r.extractor_version);
    expect(versions).toEqual(["3", null, null, null, null, null, "2", null]);
    expect(d.facts[0].quotes).toEqual(["монтаж вентиляции", "под ключ"]);
    expect(d.confirms[0]).toEqual({ confirmed_at: "2026-12-18T11:00:00Z", fields: ["services"], brief_sha_before: null, brief_sha_after: "abc" });
    expect(d.changes.map((c) => c.id)).toEqual(["c1"]);
    expect(d.dropped).toBeNull();
    expect(normalizeAdminCompanyProfile({ ...raw, admin: { dropped: { pii: 2 } } }).dropped).toEqual({ pii: 2 });
  });
});
