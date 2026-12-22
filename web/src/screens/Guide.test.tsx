// Инструкция берет номер счетчика из ссылки, только если ссылка выдана для сайта открытого проекта (отчет #1206).
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { guideUrl } from "../guides";
import Guide from "./Guide";

const me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "Новый", slug: "n" }, platform_role: "client", membership_role: "owner", admin_sections: [], connections: [],
  site: { url: "https://www.new.example/", engine: "wordpress", metrika_counter_id: null, webmaster_host_id: null, gsc_site_url: null, ga4_property_id: null },
} as unknown as Me;

function Ready() {
  return useSession().state.status === "ready" ? <Routes><Route path="/guides/:id" element={<Guide />} /></Routes> : null;
}

it.each([
  ["ссылка этого сайта", guideUrl("metrika-install-code", { counter: "12345678", site: "new.example" }), true],
  ["закладка прежнего проекта", guideUrl("metrika-install-code", { counter: "12345678", site: "old.example" }), false],
  ["старая закладка без сайта", "/guides/metrika-install-code?counter=12345678", false],
])("%s", async (_name, path, shown) => {
  render(
    <ApiProvider api={{ me: vi.fn().mockResolvedValue(me) } as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={[path]}><Ready /></MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  expect((await screen.findAllByText(/new\.example/)).length).toBeGreaterThan(0);
  expect(document.body.textContent!.includes("12345678")).toBe(shown);
});
