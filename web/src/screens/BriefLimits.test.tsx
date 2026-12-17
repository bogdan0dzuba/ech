import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type BriefPublic } from "../api/types";
import { ALL_FIELDS, briefErrorText } from "../brief-fields";
import Brief from "./Brief";

const pub: BriefPublic = {
  text: "# Облачный бриф\n", sha: "abc123def456", full_sha: "a".repeat(64), findings: [], missing: [], ready: true, approved: false,
  approved_at: null, exported_sha: null, exported_at: null, deletion_pending: false, schema_version: 2, path: null,
};

function open(saveBrief: ReturnType<typeof vi.fn>) {
  const api = {
    getBrief: vi.fn().mockResolvedValue({ data: {}, updated_at: "2026-12-15T09:00:00Z" }),
    getBriefPublic: vi.fn().mockResolvedValue(pub),
    saveBrief,
  } as unknown as Api;
  render(
    <ApiProvider api={api}>
      <Brief />
    </ApiProvider>,
  );
}

/** Длинное описание компании с абзацами и нумерацией, как в обращении владельца (Лида). */
const LONG = Array.from({ length: 12 }, (_, i) => `${i + 1}. Услуга номер ${i + 1}: подробное описание на пару предложений, чтобы текст был живым.`).join("\n\n");

describe("пределы длины полей брифа", () => {
  it("предел «Чем занимается компания» вмещает длинный текст с абзацами и нумерацией", async () => {
    const save = vi.fn().mockImplementation(async (p) => ({ data: p, updated_at: "2026-12-17T09:00:00Z" }));
    open(save);
    const text = LONG;
    expect(text.length).toBeGreaterThan(200);
    const area = (await screen.findByLabelText(/Чем занимается компания/)) as HTMLTextAreaElement;
    fireEvent.change(area, { target: { value: text } });
    const section = screen.getByRole("region", { name: "О компании" });
    fireEvent.click(within(section).getByRole("button", { name: "Сохранить раздел" }));
    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.calls[0][0].company).toBe(text.trim());
    expect(area.maxLength).toBe(-1); // вставленный текст не обрезается молча
  });

  it("текст длиннее предела: сообщение у поля с числами, сохранение не уходит", async () => {
    const save = vi.fn();
    open(save);
    const area = (await screen.findByLabelText(/Чем занимается компания/)) as HTMLTextAreaElement;
    fireEvent.change(area, { target: { value: "я".repeat(5005) } });
    expect(await screen.findByText(/5005 знаков, можно не больше 5000\. Сократите на 5/)).toBeTruthy();
    const section = screen.getByRole("region", { name: "О компании" });
    expect((within(section).getByRole("button", { name: "Сохранить раздел" }) as HTMLButtonElement).disabled).toBe(true);
    expect(save).not.toHaveBeenCalled();
  });

  it("отказ сервера называет поле и предел, а не «проверьте введенные данные»", async () => {
    const save = vi.fn().mockRejectedValue(new ApiRequestError("too_long", 422, { field: "price_note", limit: 2000 }));
    open(save);
    fireEvent.change(await screen.findByLabelText(/Цены и как о них говорить/), { target: { value: "ок" } });
    const section = screen.getByRole("region", { name: "О компании" });
    fireEvent.click(within(section).getByRole("button", { name: "Сохранить раздел" }));
    const msg = await screen.findByText(/Поле «Цены и как о них говорить»: слишком длинный текст, можно не больше 2000 знаков/);
    expect(msg.textContent).not.toMatch(/Проверьте введенные данные/);
  });
});

describe("briefErrorText", () => {
  it("называет поле и причину", () => {
    expect(briefErrorText(new ApiRequestError("too_long", 422, { field: "company", limit: 5000 }))).toContain("«Чем занимается компания»");
    expect(briefErrorText(new ApiRequestError("too_large", 422, { limit: 40000 }))).toContain("40000");
    expect(briefErrorText(new ApiRequestError("bad_value", 422, { field: "topic" }))).toContain("«Тематика»");
  });
  it("сеть и сервер остаются общими текстами", () => {
    expect(briefErrorText(new ApiRequestError("network", 0))).toMatch(/Нет связи/);
    expect(briefErrorText(new ApiRequestError("http_500", 500))).toMatch(/Сервер не смог/);
  });
  it("у каждого поля есть предел больше нуля", () => {
    for (const f of ALL_FIELDS) expect(f.limit).toBeGreaterThan(0);
  });
});
