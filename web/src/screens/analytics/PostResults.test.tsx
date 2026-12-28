import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { ApiProvider } from "../../api/context";
import { demoPostResults } from "../../api/mockPostResults";
import type { Api, PostResults as Data } from "../../api/types";
import { PostResults } from "./PostResults";

const show = (answer: () => Promise<Data>) => render(<ApiProvider api={{ getPostResults: answer } as unknown as Api}><PostResults /></ApiProvider>);

describe("Посты в соцсетях", () => {
  it("называет лучший и слабый формат и показывает числа каждого поста", async () => {
    const { container } = show(async () => demoPostResults(true));
    await screen.findByRole("heading", { name: "Посты в соцсетях: какой формат работает лучше" });
    const tg = within(container.querySelector<HTMLElement>('[data-channel="tg"]')!);
    expect(tg.getByText(/Лучший отклик у формата «Чек-лист» \(переходов в среднем 14,5 на пост\): берем чаще/)).toBeTruthy();
    expect(tg.getByText(/Самый слабый отклик у формата «Вопрос и ответ»/)).toBeTruthy();
    const row = tg.getByText("Замер кухни: что проверить").closest("tr")!;
    expect(row.textContent).toContain("271");
    expect(row.textContent).toContain("9 реакций");
    expect(container.querySelector('[data-channel="vk"]')!.textContent).toContain("судить рано: нужно хотя бы 4 поста одного формата, столько же остальных");
  });

  it("рано, нет данных и ноль это разное", async () => {
    show(async () => demoPostResults(true));
    const cells = (title: string) => [...screen.getByText(title).closest("tr")!.querySelectorAll("td.r")].map((c) => c.textContent);
    await screen.findByText("Как выбрать фасад кухни");
    expect(cells("Как выбрать фасад кухни")).toEqual(["рано", "рано"]);
    expect(cells("Сколько стоит кухня на заказ")).toEqual(["188", "рано"]);
    expect(cells("Фурнитура: что важно")).toEqual(["140", "0"]);
    const data = demoPostResults(true);
    Object.assign(data.channels[0].posts[3], { title: "Без чисел", views: null, visits: null });
    show(async () => data);
    await screen.findByText("Без чисел");
    expect(cells("Без чисел")).toEqual(["–", "–"]);
  });

  it("постов не было: блока нет", async () => {
    let asked = 0;
    const { container } = show(async () => { asked += 1; return demoPostResults(false); });
    await Promise.resolve();
    expect(asked).toBe(1);
    expect(container.textContent).toBe("");
  });

  it("длинный список раскрывается, сбой можно повторить", async () => {
    const data = demoPostResults(true);
    data.channels[0].posts.push({ ...data.channels[0].posts[4], title: "Шестой пост" });
    let fail = true;
    show(async () => { if (fail) throw new Error("x"); return data; });
    const again = await screen.findByRole("button", { name: /повтор/i });
    fail = false;
    await userEvent.click(again);
    await screen.findByText("Как выбрать фасад кухни");
    expect(screen.queryByText("Шестой пост")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Показать еще 1" }));
    expect(screen.getByText("Шестой пост")).toBeTruthy();
  });
});
