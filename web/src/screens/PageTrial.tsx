import type { PageTrial } from "../api/types";
import { fmtDate } from "../ui/kit";
import { fmtValue } from "./analytics";

/** Отказы PUT /api/site/page-watch/trial словами. */
export const TRIAL_ERROR: Record<string, string> = {
  watch_off: "Сначала включите проверку страниц.",
  edit_off: "Сначала включите «Правку страниц»: ссылки для проверки ставит она.",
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
  few_links: "Ссылки получили меньше 80% страниц первой группы.",
  few_answers: "Google ответил о слишком малом числе страниц.",
};

/** Проверка ссылок (Issue #861): жребий делит непрочитанные страницы на две группы, итог сравнивает их. */
export function PageTrialBlock({ trial, busy, onSet }: { trial: PageTrial; busy: boolean; onSet: ((on: boolean) => void) | null }) {
  const { running, last } = trial;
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
            <b>Идет проверка ссылок.</b> {running.check_from
              ? <>Ждем Google, итог после {fmtDate(running.check_from)}. Страниц со ссылкой: {fmtValue(running.linked)} из {fmtValue(running.pages)}.</>
              : <>Поставьте ссылки на страницы с пометкой «ставим ссылку» до {fmtDate(running.apply_until)}: готово {fmtValue(running.linked)} из {fmtValue(running.pages)}.</>} Контрольные страницы до итога не меняйте и ссылок на них не ставьте.
          </p>
          {onSet && <div><button type="button" className="btn sm" disabled={busy} onClick={() => onSet(false)}>Остановить без итога</button></div>}
        </>
      ) : trial.can_start && (
        <>
          <p className="small">
            Помогают ли ссылки на этом сайте, можно проверить. Жребий разделит похожие непрочитанные страницы поровну: на одни поставим ссылки за {trial.apply_days} дней, другие не трогаем. Еще через {trial.watch_days} дней сравним, сколько страниц прочитал Google. Каждую ссылку вы согласуете отдельно.
          </p>
          {onSet ? <div><button type="button" className="btn sm" disabled={busy} onClick={() => onSet(true)}>Начать проверку ссылок</button></div>
            : <p className="small muted">Начать проверку может владелец проекта.</p>}
        </>
      )}
    </div>
  );
}
