import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api/context";
import type { Api, PublishedList } from "../api/types";
import Published from "./Published";

function show(list: PublishedList | Error) {
  const listPublished = list instanceof Error ? vi.fn().mockRejectedValue(list) : vi.fn().mockResolvedValue(list);
  render(
    <ApiProvider api={{ listPublished } as unknown as Api}>
      <MemoryRouter><Published /></MemoryRouter>
    </ApiProvider>,
  );
}

describe("вышедшие материалы", () => {
  it("пусто: честное сообщение, без нулей показателей", async () => {
    show({ site_host: "v.example", items: [] });
    expect(await screen.findByText("Пока ничего не вышло")).toBeTruthy();
  });

  it("строка: дата, площадка, ссылка; позиций и трафика нет; чужая схема не ссылка", async () => {
    show({
      site_host: "v.example",
      items: [
        { article_id: "a1", title: "Расчет воздухообмена", channel: "site", manual: true, published_at: "2026-12-10T09:00:00Z", url: "https://v.example/raschet/", host: "v.example", withdrawn: false },
        { article_id: "a2", title: "Старая статья", channel: "dzen", manual: true, published_at: null, url: "javascript:alert(1)", host: null, withdrawn: true },
      ],
    });
    expect(await screen.findByText("Расчет воздухообмена")).toBeTruthy();
    expect(screen.getByText(/10\.12\.2026 · Сайт · v\.example · вручную/)).toBeTruthy();
    expect(screen.getByText(/нет данных · Дзен · вручную/)).toBeTruthy(); // даты нет: так и пишем
    const links = screen.getAllByRole("link") as HTMLAnchorElement[];
    expect(links).toHaveLength(1);
    expect(links[0].href).toBe("https://v.example/raschet/");
    expect(screen.getByText("Ссылка не указана")).toBeTruthy();
    expect(screen.getByText("Снята у нас")).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/позици(я|и) [0-9]|трафик: [0-9]|клик/i);
  });

  it("блог на поддомене: честная подпись про выкладку, у обычной строки ее нет", async () => {
    show({
      site_host: "v.example",
      items: [
        { article_id: "b1", title: "Статья в блоге", channel: "site", manual: false, published_at: "2026-12-10T09:00:00Z", url: "https://blog.v.example/stat/", host: "blog.v.example", withdrawn: false, blog: true },
        { article_id: "b2", title: "Статья на сайте", channel: "site", manual: false, published_at: "2026-12-10T09:00:00Z", url: "https://v.example/stat/", host: "v.example", withdrawn: false },
      ],
    });
    expect(await screen.findByText("Статья в блоге")).toBeTruthy();
    expect(screen.getAllByText(/Страница откроется после ближайшего обновления блога, обычно в течение часа/)).toHaveLength(1);
  });

  it("ошибка загрузки показана, список не выдуман", async () => {
    show(new Error("boom"));
    expect(await screen.findByText("Не удалось загрузить список")).toBeTruthy();
  });
});
