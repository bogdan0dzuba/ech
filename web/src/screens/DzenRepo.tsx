import type { ReactNode } from "react";
import { useApi } from "../api/context";
import type { DzenRepo as Repo } from "../api/types";
import { DZEN_REPO_BUTTON, DZEN_REPO_TITLE, DZEN_REPO_VERSION, dzenRepoSays, dzenRepoTerms } from "../dzenRepo";
import { Banner } from "../ui/kit";
import type { Act } from "./DzenSteps";

/** Лента файлом в репозитории сайта: разрешение владельца и что с файлом. children: задание разработчику вместо этого. */
export function DzenRepo({ repo, site, live, owner, busy, act, children }: {
  repo: Repo; site: string; live: boolean; owner: boolean; busy: boolean; act: Act; children: ReactNode;
}) {
  const api = useApi();
  if (repo.state === "offer" && live) return null; // лента на сайте своя, предлагать нечего
  const off = owner && <div className="row"><button className="btn ghost" type="button" disabled={busy} onClick={() => void act(() => api.forbidDzenRepo(), "Лента больше не обновляется. Файл остался на сайте.")}>Выключить обновление ленты</button></div>;
  if (repo.state === "wait") return <>
    <Banner kind="warn">Файл ленты готов. Основную ветку меняете вы, поэтому примите его на GitHub: {repo.pull ? <a href={repo.pull} target="_blank" rel="noopener noreferrer">открыть запрос</a> : "запрос от Echo AI"}.</Banner>
    {off}
  </>;
  if (repo.state === "work" || repo.state === "placed") return <>
    {live && repo.reason === null ? <p className="small">Ленту обновляет Echo AI: файл {repo.path} в вашем репозитории.</p> : <Banner kind={repo.reason === "no_access" || repo.reason === "not_live" ? "warn" : "info"}>{dzenRepoSays(repo)}</Banner>}
    {off}
  </>;
  const folder = repo.reason === "no_folder";
  return <>
    {repo.state === "stopped" && <Banner kind="warn">{dzenRepoSays(repo)}</Banner>}
    {!folder && <div className="stack" data-dzen-repo>
      <p><b>{DZEN_REPO_TITLE}</b></p>
      <ol className="tg-steps">{dzenRepoTerms(repo.path).map((t) => <li key={t}>{t}</li>)}</ol>
      {owner && <div className="row"><button className="btn primary" type="button" disabled={busy} onClick={() => void act(() => api.allowDzenRepo(DZEN_REPO_VERSION, site), "Готово. Лента появится на сайте в течение часа после выхода статьи.")}>{DZEN_REPO_BUTTON}</button></div>}
    </div>}
    {folder ? children : !live && <details><summary>Поставить ленту без нас</summary>{children}</details>}
  </>;
}
