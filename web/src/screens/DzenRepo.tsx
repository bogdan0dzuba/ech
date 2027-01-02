import type { ReactNode } from "react";
import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import type { DzenRepo as Repo } from "../api/types";
import { DZEN_REPO_BUTTON, DZEN_REPO_TITLE, DZEN_REPO_VERSION, dzenRepoSays, dzenRepoTerms } from "../dzenRepo";
import { clientDecides, decides, isOwner, isSeat } from "../roles";
import { Banner } from "../ui/kit";
import type { Act } from "./DzenSteps";

/** Лента файлом в репозитории сайта: разрешение и что с файлом. Дает его тот, кто решает, выключает и ведущий сотрудник. children: задание разработчику вместо этого. */
export function DzenRepo({ repo, site, live, busy, act, children }: {
  repo: Repo; site: string; live: boolean; busy: boolean; act: Act; children?: ReactNode;
}) {
  const api = useApi();
  const me = useMe();
  if (repo.state === "offer" && live) return null; // лента на сайте своя, предлагать нечего
  const off = (decides(me) || (isOwner(me) && !me.support)) && <div className="row"><button className="btn ghost" type="button" disabled={busy} onClick={() => void act(() => api.forbidDzenRepo(), repo.state === "placed" ? "Лента больше не обновляется. Файл остался на сайте." : "Выключено. Открытый запрос на GitHub закроем сами.")}>Выключить обновление ленты</button></div>;
  if (repo.state === "wait") return <>
    <Banner kind="warn">Файл ленты готов. Основную ветку меняете вы, поэтому примите его на GitHub: {repo.pull ? <a href={repo.pull} target="_blank" rel="noopener noreferrer">открыть запрос</a> : "запрос от Echo AI"}.</Banner>
    {off}
  </>;
  if (repo.state === "work" || repo.state === "placed") return <>
    {live && repo.reason === null ? <p className="small">Ленту обновляет Echo AI: файл {repo.path} в вашем репозитории.</p> : <Banner kind={repo.reason === "no_access" || repo.reason === "not_live" || repo.reason === "paused" ? "warn" : "info"}>{dzenRepoSays(repo, isSeat(me))}</Banner>}
    {off}
  </>;
  return <>
    {repo.state !== "offer" && <Banner kind="warn">{dzenRepoSays(repo, isSeat(me))}</Banner>}
    <div className="stack" data-dzen-repo>
      <p><b>{DZEN_REPO_TITLE}</b></p>
      <ol className="tg-steps">{dzenRepoTerms(repo.path).map((t) => <li key={t}>{t}</li>)}</ol>
      {clientDecides(me) && <p className="small muted">Разрешить может только клиент: он вошел в кабинет. Кнопка у него в «Подключениях», «Ваши разрешения».</p>}
      {decides(me) && <div className="row"><button className="btn primary" type="button" disabled={busy} onClick={() => void act(() => api.allowDzenRepo(DZEN_REPO_VERSION, site), "Готово. Лента появится на сайте в течение часа после выхода статьи.")}>{DZEN_REPO_BUTTON}</button></div>}
    </div>
    {children && !live && (repo.reason === "no_folder" ? children : <details><summary>Поставить ленту без нас</summary>{children}</details>)}
  </>;
}
