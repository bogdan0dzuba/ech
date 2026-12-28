// Белой страницы без слов быть не должно (решение 1331): что видит человек, пока ждем вход и когда упал экран.
import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api, type Me } from "../api/types";
import Layout from "../screens/Layout";
import { RequireAuth, SessionProvider } from "./session";

const me = {
  user: { id: "u", display_name: "Иван", yandex_login: "ivan", email: null, yandex_linked: true },
  client: { id: "c", name: "Сайт", slug: "s" },
  platform_role: "client", membership_role: "owner", admin_sections: [], connections: [], site: null,
} as unknown as Me;

function Broken(): never {
  throw new TypeError("нет поля");
}
const show = (read: Api["me"]) =>
  render(
    <ApiProvider api={{ me: read } as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/ok"]}>
          <Routes>
            <Route element={<RequireAuth />}>
              <Route element={<Layout />}>
                <Route path="connect" element={<Broken />} />
                <Route path="ok" element={<Link to="/connect">к сломанному</Link>} />
                <Route path="analytics" element={<p>аналитика открыта</p>} />
              </Route>
            </Route>
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("вход проверяется с видимой надписью, повтор тоже", async () => {
  let fail: (e: unknown) => void = () => {};
  const read = vi.fn(() => new Promise<Me>((_, no) => (fail = no)));
  show(read);
  expect(screen.getByText("Проверяем вход…")).toBeTruthy();
  await act(async () => fail(new ApiRequestError("timeout", 0)));
  expect(screen.getByText("Сервер не ответил вовремя. Проверьте интернет и повторите.")).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "Повторить" }));
  expect(screen.getByText("Проверяем вход…")).toBeTruthy();
  expect(read).toHaveBeenLastCalledWith(undefined, true);
  await act(async () => fail(new ApiRequestError("network", 0)));
  expect(screen.getByText("Не удалось проверить вход")).toBeTruthy();
});

it("кабинета для входа нет: не сбой, а объяснение и «Выйти» (Issue #1778)", async () => {
  const logout = vi.fn().mockResolvedValue(undefined);
  render(
    <ApiProvider api={{ me: vi.fn().mockRejectedValue(new ApiRequestError("no_client", 403)), logout } as unknown as Api}>
      <SessionProvider>
        <MemoryRouter>
          <Routes>
            <Route element={<RequireAuth />}><Route path="/" element={<p>кабинет</p>} /></Route>
            <Route path="/login" element={<p>экран входа</p>} />
          </Routes>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  expect(await screen.findByText("Кабинет для вас не открыт")).toBeTruthy();
  expect(screen.queryByText("Не удалось проверить вход")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Выйти" }));
  expect(logout).toHaveBeenCalledTimes(1);
  expect(await screen.findByText("экран входа")).toBeTruthy();
});

it("упал один экран: меню на месте, другой раздел открывается", async () => {
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  show(vi.fn().mockResolvedValue(me));
  await userEvent.click(await screen.findByRole("link", { name: "к сломанному" }));
  expect(screen.getByRole("alert").textContent).toContain("Экран не открылся");
  await userEvent.click(screen.getByRole("link", { name: "Аналитика" }));
  expect(screen.getByText("аналитика открыта")).toBeTruthy();
  expect(screen.queryByText("Экран не открылся")).toBeNull();
});
