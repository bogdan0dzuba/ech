import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, AuditEntry } from "../api/types";
import Audit, { detailText } from "./Audit";

const hash = "a".repeat(64);
const entry: AuditEntry = {
  id: "1", at: "2026-12-19T10:00:00Z", actor_role: "admin", actor_name: null,
  action: "domain_move.cancel", object_id: "project",
  detail: { cancel_reason: "duplicate", source_stamp: hash, target_stamp: hash, host_stamp: hash },
};

describe("Журнал переходов домена", () => {
  it("скрывает хеши и показывает понятную причину отмены", () => {
    const text = detailText({ ...entry.detail, extra: [hash, "видно"] });
    expect(text).toContain("Причина отмены: Дубликат");
    expect(text).toContain("видно");
    expect(text).not.toContain(hash);
    expect(text).not.toContain("stamp");
    expect(detailText({ source_stamp: hash })).toBe("нет данных");
  });

  it("показывает название действия и фильтр переходов", async () => {
    const listAudit = vi.fn().mockResolvedValue({ items: [entry], next_before: null });
    render(<ApiProvider api={{ listAudit } as unknown as Api}><MemoryRouter><Audit /></MemoryRouter></ApiProvider>);
    expect(await screen.findByText("Подготовка нового домена отменена")).toBeTruthy();
    expect(screen.getByText(/Причина отмены: Дубликат/)).toBeTruthy();
    expect(screen.queryByText(new RegExp(hash))).toBeNull();
    fireEvent.change(screen.getByLabelText("Показать"), { target: { value: "domain_move" } });
    expect(listAudit).toHaveBeenLastCalledWith({ action: "domain_move", before: undefined });
  });
});
