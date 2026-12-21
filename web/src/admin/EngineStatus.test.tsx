import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type EngineStatus } from "../api/types";
import EngineStatusPage from "./EngineStatus";

const data: EngineStatus = {
  generated_at: "2026-12-21T10:00:00Z", connections: { yandex_active: null },
  clients: { total: 0, active: null },
  sites: { total: 0, enabled: 0, unique_domains: 0, without_data_24h: null, published_30d: 0 },
  analytics: { sites_with_data: null, latest_at: "invalid" },
  articles: { total: 0, published: 0 }, queue: { queued: 0, running: 0 },
  errors: { publications: 0, analytics: null }, capacity: { publisher_clients_per_run: 100 },
      resources: { cpu_load_1m: 1.25, cpu_visible: 4, ram_available_bytes: 1073741824, ram_total_bytes: 2147483648, disk_free_bytes: null, disk_total_bytes: null },
};

function show(getEngineStatus: ReturnType<typeof vi.fn>) {
  render(<ApiProvider api={{ getEngineStatus } as unknown as Api}><MemoryRouter><EngineStatusPage /></MemoryRouter></ApiProvider>);
}

describe("состояние движка", () => {
  it("различает ноль и отсутствие данных, обновляет сводку", async () => {
    const get = vi.fn().mockResolvedValue(data);
    show(get);
    const total = await screen.findByText("Клиенты всего");
    expect(total.nextElementSibling?.textContent).toBe("0");
    expect(screen.getByText("Активные клиенты").nextElementSibling?.textContent).toBe("нет данных");
    expect(screen.getByText("Последний успешный сбор").nextElementSibling?.textContent).toBe("нет данных");
    fireEvent.click(screen.getByRole("button", { name: "Обновить" }));
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
  });

  it("показывает ошибку и позволяет повторить запрос", async () => {
    const get = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValue(data);
    show(get);
    await screen.findByRole("alert");
    fireEvent.click(screen.getByRole("button", { name: "Повторить" }));
    await screen.findByText("Клиенты всего");
  });

  it("при отказе сервера не показывает данные", async () => {
    show(vi.fn().mockRejectedValue(new ApiRequestError("super_admin_only", 403)));
    await screen.findByText("Раздел только для суперадмина");
    expect(screen.queryByText("Клиенты всего")).toBeNull();
  });
});
