import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { DzenAccess, PageEditState } from "../api/types";
import { pageEditError } from "../pageEdit";
import { LoadingBlock, useAsync } from "../ui/kit";
import { dzenError } from "./DzenAccess";
import { DzenRepo } from "./DzenRepo";
import { OldPostsConsent, oldPostsShown } from "./OldPostsConsent";
import { PageEditOffer } from "./PageEditConsent";
import { PageMergeAsk } from "./PageMerge";

/** Правка страниц: просьба, а у включенной (ее включает и подключение репозитория) кнопка выключения. */
function Pages({ first }: { first: PageEditState }) {
  const api = useApi();
  const [state, setState] = useState(first);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const off = async () => {
    setBusy(true); setProblem(null);
    try { setState(await api.setPageEditPermission(false)); } catch (e) { setProblem(pageEditError(e)); }
    setBusy(false);
  };
  return (
    <>
      {state.enabled && (
        <div className="stack" data-role="page-permission">
          <p className="small">Правка страниц разрешена: заголовки, описания и ссылки меняет сотрудник Echo AI.</p>
          <div><button type="button" className="btn sm" disabled={busy} onClick={() => void off()}>Выключить правку страниц</button></div>
          {problem && <p className="small" role="alert">{problem}</p>}
        </div>
      )}
      <PageEditOffer state={state} onState={setState} />
    </>
  );
}

/** Лента Дзена файлом в репозитории: канал и заявку ведет менеджер, разрешение дает клиент. */
function Dzen({ first, live }: { first: DzenAccess; live: boolean }) {
  const [data, setData] = useState(first);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const act = async (run: () => Promise<DzenAccess>, done: string | null) => {
    setBusy(true); setProblem(null); setNotice(null);
    try { setData(await run()); setNotice(done); return true; } catch (e) { setProblem(dzenError(e)); return false; } finally { setBusy(false); }
  };
  return (
    <div className="stack" data-role="dzen-permission">
      {data.repo && data.setup?.site && <DzenRepo repo={data.repo} site={data.setup.site} live={live} busy={busy} act={act} />}
      {notice && <p className="small" role="status">{notice}</p>}
      {problem && <p className="small" role="alert">{problem}</p>}
    </div>
  );
}

/**
 * Разрешения менять сайт у клиента, который вошел в кабинет сотрудника (Issue #1671). Подключениями он не занимается, поэтому здесь
 * только то, что можно разрешить или выключить. Не прочиталось: так и сказано, остальные разрешения доступны.
 */
export function SeatPermissions({ wordpress }: { wordpress: boolean }) {
  const api = useApi();
  const q = useAsync(async () => {
    const [old, pages, merge] = await Promise.allSettled([api.getSiteEdit(), api.getPageEdit(), api.getPageMerge()]);
    const got = <T,>(r: PromiseSettledResult<T>) => (r.status === "fulfilled" ? r.value : null);
    return { old: got(old), pages: got(pages), merge: got(merge) };
  }, [api]);
  // отдельно: предлагаем ленту, только если своей на сайте нет, а сайт может отвечать долго
  const z = useAsync(async () => {
    const access = await api.getDzenAccess();
    if (!access.url || !access.repo || !access.setup?.site) return null;
    const offer = access.repo.state === "offer";
    const feed = await api.getDzenFeed().then((f) => f.state, (e) => { if (offer) throw e; return null; }); // выключить можно и без ответа сайта
    return offer && feed !== "not_found" && feed !== "no_data" ? null : { access, live: feed === "ok" };
  }, [api]);
  const dzen = z.status === "ready" ? z.data : null;
  const d = q.status === "ready" ? q.data : null;
  const old = d?.old && oldPostsShown(d.old) ? d.old : null;
  const pages = d?.pages && (d.pages.enabled || d.pages.available) ? d.pages : null;
  const merge = d?.merge && (d.merge.enabled || d.merge.available) ? d.merge : null;
  const failed = d !== null && (!(d.old && d.pages && d.merge) || z.status === "error");
  return (
    <section className="card stack" aria-labelledby="seat-allow">
      <h2 id="seat-allow">Ваши разрешения</h2>
      {!d ? <LoadingBlock /> : (
        <>
          {(old || pages || merge || dzen) && <p className="small">Менять сайт мы можем только с разрешения. Дать его можете только вы, выключить вы или ваш менеджер.</p>}
          {old && <OldPostsConsent first={old} />}
          {pages && <Pages first={pages} />}
          {merge && <PageMergeAsk first={merge} />}
          {dzen && <Dzen first={dzen.access} live={dzen.live} />}
          {wordpress && <p className="small"><Link to="/edit">Правка записей, которые опубликовал Echo AI</Link></p>}
          {failed && <p className="small" role="alert">Часть разрешений не загрузилась. Обновите экран.</p>}
          {!old && !pages && !merge && !dzen && z.status !== "loading" && !wordpress && !failed && <p className="small muted">Сейчас разрешать нечего.</p>}
        </>
      )}
    </section>
  );
}
