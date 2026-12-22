import type { PageTrial } from "../api/types";
import { fmtDate } from "../ui/kit";
import { fmtValue } from "./analyticsModel";

/** Отказы PUT /api/site/page-watch/trial словами. */
export const TRIAL_ERROR: Record<string, string> = {
  watch_off: "Сначала включите проверку страниц.",
  edit_off: "Сначала включите «Правку страниц» и проверьте доступ к репозиторию сайта: ссылки ставит она.",
  trial_control: "Эта страница в контрольной группе. До итога проверки ссылок ее не трогаем.",
  few_pages: "Непрочитанных страниц для двух групп пока мало.",
  trial_running: "Проверка уже идет. Обновите экран.",
  no_trial: "Проверка уже закончилась. Обновите экран.",
};

const RESULT: Record<NonNullable<PageTrial["last"]>["result"], string> = {
  helped: "Ссылки помогли: разница не похожа на случайность. Поставьте их и на остальные страницы.",
  worse: "Со ссылками Google прочитал меньше страниц. Новых ссылок пока не ставьте, сначала разберемся.",
  not_proven: "Польза ссылок не доказана: такая разница могла выйти случайно.",
  no_data: "Итога нет.",
};
const NO_DATA: Record<string, string> = {
  few_links: "Ссылка стояла меньше чем на 80% нужных страниц.",
  few_answers: "Google ответил о слишком малом числе страниц.",
};

const path = (url: string) => { try { return decodeURI(url.replace(/^https?:\/\/[^/]+/i, "")) || "/"; } catch { return url; } };

/** Проверка ссылок (Issue #861): жребий делит непрочитанные страницы на две группы, итог сравнивает их. */
export function PageTrialBlock({ trial, busy, onSet, onLink = null, onLinks = null }: { trial: PageTrial; busy: boolean; onSet: ((on: boolean) => void) | null; onLink?: ((url: string) => void) | null; onLinks?: ((urls: string[]) => void) | null }) {
  const { running, last } = trial;
  const over = running?.check_from ? Date.parse(running.check_from) < Date.now() : false;
  if (!running && !last && !trial.can_start) return null;
  return (
    <div className="stack" data-role="page-trial" style={{ gap: 6 }}>
      {last && (
        <p className="small" data-result={last.result}>
          <b>Проверка ссылок, {fmtDate(last.finished_at)}.</b> {RESULT[last.result]} {last.result === "no_data"
            ? NO_DATA[last.reason ?? ""]
            : <>Google прочитал со ссылкой {fmtValue(last.link.read)} из {fmtValue(last.link.pages)}, без ссылки {fmtValue(last.control.read)} из {fmtValue(last.control.pages)}.</>}
        </p>
      )}
      {running ? (
        <>
          <p className="small">
            <b>Идет проверка ссылок.</b> {over
              ? <>Срок прошел, собираем последние ответы Google, обычно до недели.</>
              : running.check_from ? <>Ждем Google, итог после {fmtDate(running.check_from)}. Страниц со ссылкой: {fmtValue(running.linked)} из {fmtValue(running.pages)}.</>
              : <>Поставьте ссылки на страницы из списка до {fmtDate(running.apply_until)}: готово {fmtValue(running.linked)} из {fmtValue(running.pages)}.</>} Контрольные страницы до итога не меняйте и ссылок на них не ставьте.
          </p>
          {!running.check_from && running.todo.length > 0 && onLinks && (
            <div><button type="button" className="btn sm primary" onClick={() => onLinks(running.todo)}>Подобрать ссылки на все страницы ({fmtValue(running.todo.length)})</button></div>
          )}
          {!running.check_from && running.todo.length > 0 && (
            <details data-role="trial-todo">
              <summary className="small">Каким страницам нужна ссылка ({fmtValue(running.todo.length)})</summary>
              <div className="stack" style={{ gap: 6, marginTop: 6 }}>
                {running.todo.map((url) => (
                  <div key={url} className="row small" style={{ gap: 8 }}>
                    <a href={url} target="_blank" rel="noopener noreferrer" style={{ overflowWrap: "anywhere" }}>{path(url)}</a>
                    {onLink && <button type="button" className="btn sm" onClick={() => onLink(url)}>Подобрать место</button>}
                  </div>
                ))}
              </div>
            </details>
          )}
          {onSet && <div><button type="button" className="btn sm" disabled={busy} onClick={() => onSet(false)}>Остановить без итога</button></div>}
        </>
      ) : trial.can_start && (
        <>
          <p className="small">
            Помогают ли ссылки на этом сайте, можно проверить. Жребий разделит похожие непрочитанные страницы поровну: на одни поставим ссылки за {trial.apply_days} дней, другие не трогаем. Еще через {trial.watch_days} дней сравним, сколько страниц прочитал Google. Каждую ссылку вы увидите заранее, согласовать можно весь список сразу.
          </p>
          {onSet ? <div><button type="button" className="btn sm" disabled={busy} onClick={() => onSet(true)}>Начать проверку ссылок</button></div>
            : <p className="small muted">Начать проверку может владелец проекта.</p>}
        </>
      )}
    </div>
  );
}
