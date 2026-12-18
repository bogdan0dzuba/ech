import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { normalizeAdminRepoAccess, normalizeRepoFormatSuggestion } from "../api/client";
import { ApiProvider } from "../api/context";
import { ApiRequestError, type Api } from "../api/types";
import RepoFormatPanel from "./RepoFormat";

const FORMAT = {
  generator: "astro", dir: "src/content/blog", file: "{slug}.md", url: "https://acme.example/blog/{slug}/",
  fields: { title: "title", date: "pubDate" }, date_format: "date", static: { draft: false }, body: "html",
};

function show(access: unknown, extra: Partial<Record<keyof Api, unknown>> = {}) {
  const api = {
    getClientRepoAccess: vi.fn().mockResolvedValue(normalizeAdminRepoAccess(access)),
    suggestClientRepoFormat: vi.fn(),
    setClientRepoFormat: vi.fn(),
    ...extra,
  };
  render(
    <ApiProvider api={api as unknown as Api}>
      <RepoFormatPanel clientId="c1" name="Acme" onClose={() => {}} />
    </ApiProvider>,
  );
  return api;
}

describe("Формат статьи на сайте (этап 4а, Issue #754)", () => {
  it("без доступа кнопки предложения нет", async () => {
    show({ status: "none" });
    expect(await screen.findByText(/не сохранил доступ/)).toBeTruthy();
    expect(screen.queryByText("Предложить формат")).toBeNull();
  });

  it("предложение с предупреждениями, правка и подтверждение тем же форматом", async () => {
    const suggestion = normalizeRepoFormatSuggestion({
      repo: "acme-web/site", format: FORMAT, warnings: ["unfilled_keys", "no_deploy_workflow"],
      evidence: { dir: "src/content/blog", files: { md: 3 }, url_confirmed: true, deploy_workflows: [], unfilled_keys: ["author"] },
    });
    const api = show(
      { status: "no_format", repo: "acme-web/site" },
      {
        suggestClientRepoFormat: vi.fn().mockResolvedValue(suggestion),
        setClientRepoFormat: vi.fn().mockResolvedValue(normalizeAdminRepoAccess({ status: "active", repo: "acme-web/site", format: FORMAT })),
      },
    );
    fireEvent.click(await screen.findByText("Предложить формат"));
    expect(await screen.findByText(/сборка упадет после слияния/)).toBeTruthy();
    expect(screen.getByText(/после слияния сайт может не обновиться сам/)).toBeTruthy();
    expect(screen.getByText(/ключи, которые мы не заполняем: author/)).toBeTruthy();
    const box = screen.getByLabelText(/Формат \(JSON\)/) as HTMLTextAreaElement;
    expect(JSON.parse(box.value)).toEqual(FORMAT);
    fireEvent.change(box, { target: { value: JSON.stringify({ ...FORMAT, static: { draft: false, author: "Команда" } }) } });
    fireEvent.click(screen.getByText("Подтвердить формат"));
    expect(await screen.findByText(/Формат подтвержден\. Статьи клиента/)).toBeTruthy();
    expect(api.setClientRepoFormat).toHaveBeenCalledWith("c1", { ...FORMAT, static: { draft: false, author: "Команда" } }, "acme-web/site");
    expect(screen.getByText(/Предложение по репозиторию acme-web\/site/)).toBeTruthy();
  });

  it("признаки кода продукта видны по названиям (приемка PR 953, Н1)", async () => {
    const suggestion = normalizeRepoFormatSuggestion({
      repo: "acme-web/site", format: FORMAT, warnings: ["product_code"],
      evidence: { dir: "src/content/blog", files: { md: 3 }, url_confirmed: true, deploy_workflows: ["deploy.yml"], unfilled_keys: [], product_signs: ["docker", "server_code", "many_workflows"] },
    });
    show({ status: "no_format", repo: "acme-web/site" }, { suggestClientRepoFormat: vi.fn().mockResolvedValue(suggestion) });
    fireEvent.click(await screen.findByText("Предложить формат"));
    expect(await screen.findByText(/признаки кода продукта: Dockerfile или compose, серверный код, больше 3 работ CI \(слабый признак\)/)).toBeTruthy();
    expect(screen.getByText(/отдельный репозиторий статей или правило основной ветки/)).toBeTruthy();
  });

  it("неверный JSON не уходит на сервер, отказ сервера показывает код", async () => {
    const api = show(
      { status: "no_format", repo: "acme-web/site" },
      { setClientRepoFormat: vi.fn().mockRejectedValue(new ApiRequestError("format", 422, { detail: "format_dir" })) },
    );
    const box = (await screen.findByLabelText(/Формат \(JSON\)/)) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "{не json" } });
    fireEvent.click(screen.getByText("Подтвердить формат"));
    expect(await screen.findByText(/не разобрался как JSON/)).toBeTruthy();
    expect(api.setClientRepoFormat).not.toHaveBeenCalled();
    fireEvent.change(box, { target: { value: JSON.stringify(FORMAT) } });
    fireEvent.click(screen.getByText("Подтвердить формат"));
    expect(await screen.findByText(/Сервер отклонил формат: format_dir/)).toBeTruthy();
  });

  it("отказ предложения словами, а не кодом", async () => {
    show({ status: "no_format", repo: "acme-web/site" }, { suggestClientRepoFormat: vi.fn().mockRejectedValue(new ApiRequestError("rate_limited", 429)) });
    fireEvent.click(await screen.findByText("Предложить формат"));
    expect(await screen.findByText(/повторите через 10 секунд/)).toBeTruthy();
  });

  it("смена репозитория между предложением и подтверждением и закрытый клиент: понятный отказ", async () => {
    const api = show(
      { status: "no_format", repo: "acme-web/site" },
      { setClientRepoFormat: vi.fn().mockRejectedValue(new ApiRequestError("repo_changed", 409)),
        suggestClientRepoFormat: vi.fn().mockRejectedValue(new ApiRequestError("service_hold", 409)) },
    );
    const box = (await screen.findByLabelText(/Формат \(JSON\)/)) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: JSON.stringify(FORMAT) } });
    fireEvent.click(screen.getByText("Подтвердить формат"));
    expect(await screen.findByText(/сменил репозиторий после предложения/)).toBeTruthy();
    expect(api.setClientRepoFormat).toHaveBeenCalledWith("c1", FORMAT, "acme-web/site");
    fireEvent.click(screen.getByText("Предложить формат"));
    expect(await screen.findByText(/Клиент закрыт или идет удаление/)).toBeTruthy();
  });

  it("предел GitHub не выдается за наш предел в 10 секунд", async () => {
    show({ status: "no_format", repo: "acme-web/site" }, { suggestClientRepoFormat: vi.fn().mockRejectedValue(new ApiRequestError("github_rate_limited", 503)) });
    fireEvent.click(await screen.findByText("Предложить формат"));
    expect(await screen.findByText(/GitHub временно ограничил запросы/)).toBeTruthy();
    expect(screen.queryByText(/10 секунд/)).toBeNull();
  });
});
