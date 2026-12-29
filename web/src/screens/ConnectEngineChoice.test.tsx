import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, Engine, Me, SiteProbe } from "../api/types";
import { SessionProvider, useSession } from "../auth/session";
import Connect from "./Connect";

// Шаг «Сайт»: выбор движка клиентом главнее автоопределения (поручение владельца 18.12.2026, пункт 1). Сохраненный у этого
// же сайта движок проба молча не перекрывает; «не знаю», которое ставит «Новый проект», заранее не отмечено.

const me = (engine: Engine): Me => ({
  user: { id: "u", display_name: "Иван", yandex_login: "i", email: null, yandex_linked: true },
  client: { id: "c", name: "А", slug: "a" }, platform_role: "client", membership_role: "owner", admin_sections: [],
  connections: [], site: { url: "https://a.example", engine, metrika_counter_id: null, webmaster_host_id: null },
});
const probe = (engine: SiteProbe["engine"]): SiteProbe => ({
  url: "https://a.example", checked_at: "2026-12-18T10:00:00Z", status: "ok", reason: null, engine,
  counters: { status: "no_data", ids: [] },
});

let reload: () => Promise<unknown>;
function Ready({ children }: { children: React.ReactNode }) {
  const { state, refreshQuiet } = useSession();
  reload = refreshQuiet;
  return state.status === "ready" ? <>{children}</> : null;
}

async function open(m: Me, p: SiteProbe | null) {
  const api = { me: vi.fn().mockResolvedValue(m), getProbe: vi.fn().mockResolvedValue(p), probeSite: vi.fn(), saveSite: vi.fn().mockResolvedValue(m.site) };
  render(
    <ApiProvider api={api as unknown as Api}>
      <SessionProvider>
        <MemoryRouter initialEntries={["/connect?step=site&guided=1"]}>
          <Ready><Connect /></Ready>
        </MemoryRouter>
      </SessionProvider>
    </ApiProvider>,
  );
  return api;
}

describe("шаг «Сайт»: адрес сменили в другом окне", () => {
  it.each([[false, "https://www.new.example"], [true, "https://typed.example"]])("поле изменено человеком: %s, отправляется %s", async (touched, sent) => {
    const old = me("static");
    const api = await open(old, null);
    const field = (await screen.findByLabelText(/Адрес сайта/)) as HTMLInputElement;
    if (touched) {
      await userEvent.clear(field);
      await userEvent.type(field, sent);
    }
    api.me.mockResolvedValue({ ...old, site: { ...old.site!, url: "https://www.new.example" } });
    await act(async () => void (await reload()));
    expect(field.value).toBe(sent);
    if (touched) return;
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ url: sent, expected: expect.objectContaining({ url: sent }) })));
  });
});

describe("шаг «Сайт»: выбор движка клиентом", () => {
  it("клиент указал «Сайт из репозитория GitHub», проба думает иначе: выбор остается, расхождение показано", async () => {
    const api = await open(me("static"), probe("wordpress"));
    expect(await screen.findByText(/Оставляем ваш выбор/)).toBeTruthy();
    expect((screen.getByRole("radio", { name: /Сайт из репозитория GitHub/ }) as HTMLInputElement).checked).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ engine: "static" })));
  });

  it("одним нажатием можно взять ответ пробы", async () => {
    const api = await open(me("static"), probe("wordpress"));
    await userEvent.click(await screen.findByRole("button", { name: "Это WordPress" }));
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ engine: "wordpress" })));
  });

  it("«не знаю» от «Нового проекта» заранее не отмечено: без выбора «Дальше» просит выбрать", async () => {
    const api = await open(me("unknown"), probe("unknown"));
    await screen.findByText("На чем сделан сайт", { selector: "legend" });
    expect(screen.getAllByRole("radio").some((r) => (r as HTMLInputElement).checked)).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    expect(await screen.findByText(/Выберите, на чем сделан сайт/)).toBeTruthy();
    expect(api.saveSite).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("radio", { name: /Сайт из репозитория GitHub/ }));
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ engine: "static" })));
  });

  it("«Не знаю» принимаем: просьба выбрать уходит, рядом сказано, что это не помешает", async () => {
    const api = await open(me("unknown"), probe("unknown"));
    await screen.findByText("На чем сделан сайт", { selector: "legend" });
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    expect(await screen.findByText(/Выберите, на чем сделан сайт/)).toBeTruthy();
    await userEvent.click(screen.getByRole("radio", { name: /Не знаю/ }));
    expect(screen.queryByText(/Выберите, на чем сделан сайт/)).toBeNull();
    expect(screen.getByText(/Это не помешает: нажмите «Дальше»/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ engine: "unknown" })));
  });

  it("движок еще не выбран, проба узнала: берем ответ пробы, как раньше", async () => {
    const api = await open(me("unknown"), probe("tilda"));
    expect(await screen.findByText(/Определили по коду сайта/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ engine: "tilda" })));
  });

  it("смена адреса: движок прежнего сайта не переносится и не сохраняется как выбор клиента", async () => {
    const api = await open(me("wordpress"), probe("wordpress"));
    api.probeSite.mockResolvedValue({ ...probe("unknown"), url: "https://b.example" });
    const input = (await screen.findByLabelText(/Адрес сайта/)) as HTMLInputElement;
    await userEvent.clear(input);
    await userEvent.type(input, "b.example");
    await userEvent.click(screen.getByRole("button", { name: "Проверить сайт" }));
    await waitFor(() => expect(api.probeSite).toHaveBeenCalled());
    await screen.findByText("На чем сделан сайт", { selector: "legend" });
    expect((screen.getByRole("radio", { name: /WordPress/ }) as HTMLInputElement).checked).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    expect(await screen.findByText(/Выберите, на чем сделан сайт/)).toBeTruthy();
    expect(api.saveSite).not.toHaveBeenCalled();
  });

  it("«Это не так» на новом адресе открывает выбор движка, отмечен определенный, выбор клиента сохраняется", async () => {
    const api = await open(me("wordpress"), probe("wordpress"));
    api.probeSite.mockResolvedValue({ ...probe("wordpress"), url: "https://b.example" });
    const input = (await screen.findByLabelText(/Адрес сайта/)) as HTMLInputElement;
    await userEvent.clear(input);
    await userEvent.type(input, "b.example");
    await userEvent.click(screen.getByRole("button", { name: "Проверить сайт" }));
    await userEvent.click(await screen.findByRole("button", { name: "Это не так" }));
    expect((screen.getByRole("radio", { name: /WordPress/ }) as HTMLInputElement).checked).toBe(true);
    await userEvent.click(screen.getByRole("radio", { name: /Тильда/ }));
    await userEvent.click(screen.getByRole("button", { name: "Дальше" }));
    await waitFor(() => expect(api.saveSite).toHaveBeenCalledWith(expect.objectContaining({ url: "https://b.example", engine: "tilda" })));
  });

  it("адрес сменили в другом окне: сохраненную проверку нового сайта спрашиваем заново (№1206)", async () => {
    const api = await open(me("unknown"), probe("unknown"));
    await waitFor(() => expect(api.getProbe).toHaveBeenCalledTimes(1));
    const moved = me("unknown");
    moved.site = { ...moved.site!, url: "https://b.example" };
    api.me.mockResolvedValue(moved);
    api.getProbe.mockResolvedValue({ ...probe("tilda"), url: "https://b.example" });
    await act(async () => { await reload(); });
    await waitFor(() => expect(api.getProbe).toHaveBeenCalledTimes(2));
    expect((await screen.findAllByText(/Тильд/)).length).toBeGreaterThan(0);
  });
});
