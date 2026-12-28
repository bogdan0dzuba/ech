import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Me } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import { DzenAccess } from "./DzenAccess";

afterEach(cleanup);
const user: Me = {
  user: { id: "u", display_name: "Иван", yandex_login: null, email: null, yandex_linked: false },
  client: { id: "a", name: "Проект", slug: "a" }, platform_role: "client", membership_role: "owner",
  admin_sections: [], connections: [], site: null,
};

const Ready = ({ channel }: { channel: string | null }) => (useSession().state.status === "ready" ? <DzenAccess channel={channel} /> : null);

it("Telegram подключили рядом: подсказка сменилась, набранный адрес остался", async () => {
  const getDzenAccess = vi.fn().mockResolvedValueOnce({ url: null, telegram: null }).mockResolvedValue({ url: null, telegram: "kuhni" });
  const api = { me: vi.fn().mockResolvedValue(user), getDzenAccess } as unknown as Api;
  const tree = (channel: string | null) => <MemoryRouter><ApiProvider api={api}><SessionProvider><Ready channel={channel} /></SessionProvider></ApiProvider></MemoryRouter>;
  const { rerender } = render(tree(null));
  await userEvent.type(await screen.findByLabelText("Адрес канала в Дзене"), "dzen.ru/kuhni");
  rerender(tree("none:"));
  expect(getDzenAccess).toHaveBeenCalledTimes(1);
  rerender(tree("active:kuhni"));
  await waitFor(() => expect(screen.queryByText(/Сначала подключите открытый/)).toBeNull());
  expect(screen.getByRole("link", { name: "@kuhni" })).toBeTruthy();
  expect(screen.getByLabelText<HTMLInputElement>("Адрес канала в Дзене").value).toBe("dzen.ru/kuhni");
});
