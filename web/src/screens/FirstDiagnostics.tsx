import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { Me, SitePlanState } from "../api/types";
import { retryText } from "../analysis";
import { isOwner, isTeam } from "../roles";
import { Badge } from "../ui/kit";

/** Сколько раз экран сам просит сервер запустить первую диагностику, если лимит или занятость отложили запуск (Issue #439). */
export const MAX_AUTO_TRIES = 3;
const POLL_MS = 5000;
const MAX_POLLS = 120; // 10 минут: дальше честно «идет дольше обычного»

export type DiagView =
  | { kind: "no_site" }
  | { kind: "running" }
  | { kind: "waiting"; minutes: number; owner: boolean; gaveUp: boolean }
  | { kind: "ready"; items: number; high: number; checked: number }
  | { kind: "no_data"; reason: string };

/** Причина с сервера после «Нет данных:»: внутри предложения, со строчной («Сайт с таким...» -> «сайт с таким...», Issue #696).
 * Слово из заглавных (DNS, TLS) не трогаем. */
export function midSentence(reason: string): string {
  return /^\p{Lu}\p{Ll}/u.test(reason) ? reason.charAt(0).toLowerCase() + reason.slice(1) : reason;
}

/** Что показывает блок «Первая диагностика» по состоянию сервера. Нет данных = «нет данных» с причиной, не ноль и не «в порядке». */
export function diagView(s: SitePlanState, owner: boolean, tries: number, failed = false): DiagView {
  if (s.site === null) return { kind: "no_site" };
  if (s.running) return { kind: "running" };
  if (s.waiting) return { kind: "waiting", minutes: Math.max(1, Math.ceil(s.retry_after / 60)), owner, gaveUp: failed || tries >= MAX_AUTO_TRIES };
  if (!s.plan) return { kind: "no_data", reason: "проверка еще не запускалась" };
  if (s.plan.status !== "ok") return { kind: "no_data", reason: s.plan.reason ?? "причина неизвестна" };
  return { kind: "ready", items: s.plan.totals.items, high: s.plan.totals.high, checked: s.plan.crawl.checked };
}

/** Проверка сайта не удалась, и сам сервер ее больше не повторит (№1206): причина словами, без советов после нее (что делать, говорит сам экран). null: повтор еще будет или беды нет. */
export function siteGaveUp(s: SitePlanState): string | null {
  if (!s.site || s.plan?.status !== "no_data" || s.running || s.waiting || s.outdated || s.retry_at) return null;
  const reason = s.plan.reason ?? "причина неизвестна";
  return /^.*?[.!?](?=\s|$)/s.exec(reason)?.[0] ?? reason; // без lookbehind: Safari 16.0-16.3 его не знает, и экран не открылся бы
}

type Load = { status: "loading" } | { status: "error" } | { status: "ready"; data: SitePlanState };

/** Блок «Обзора»: первая диагностика сайта. Запускает ее сервер после сохранения сайта; если запуск отложен (лимит, занятость),
 * владелец при открытии «Обзора» просит сервер повторить (не больше MAX_AUTO_TRIES раз), лимиты сервер не обходит. */
export default function FirstDiagnostics({ me }: { me: Me }) {
  const api = useApi();
  const owner = isOwner(me);
  const [view, setView] = useState<Load>({ status: "loading" });
  const tries = useRef(0);
  const polls = useRef(0);
  // Запрос автозапуска упал: честно «запустите вручную», а не вечное «Запускаем».
  const [failed, setFailed] = useState(false);

  const load = useCallback(() => {
    return api.getSitePlan().then(
      (data) => setView({ status: "ready", data }),
      () => setView((v) => (v.status === "ready" ? v : { status: "error" })),
    );
  }, [api]);

  useEffect(() => {
    void load();
  }, [load]);

  const data = view.status === "ready" ? view.data : null;

  // Идет проверка: спрашиваем сервер раз в несколько секунд, пока не придет результат.
  useEffect(() => {
    if (!data?.running || polls.current >= MAX_POLLS) return;
    const t = setTimeout(() => {
      polls.current += 1;
      void load();
    }, POLL_MS);
    return () => clearTimeout(t);
  }, [view, data, load]);

  // Запуск отложен: владелец просит сервер поставить его (когда пройдет лимит), сервер сам проверяет, что запускать нечего или рано.
  useEffect(() => {
    if (!data || !owner || failed || data.running || !data.waiting || tries.current >= MAX_AUTO_TRIES) return;
    const t = setTimeout(
      () => {
        tries.current += 1;
        api.autoSitePlan().then(
          (d) => setView({ status: "ready", data: d }),
          () => setFailed(true),
        );
      },
      Math.min(data.retry_after, 600) * 1000,
    );
    return () => clearTimeout(t);
  }, [view, data, owner, failed, api]);

  const team = isTeam(me);
  const again = retryText(data?.retry_at);
  const v: DiagView | null = data ? diagView(data, owner, tries.current, failed) : null;
  return (
    <section className="sec stack" aria-labelledby="diag-h" data-testid="first-diagnostics">
      <div className="panel-title">
        <h2 id="diag-h">Первая диагностика сайта</h2>
      </div>
      {view.status === "loading" && <p className="small muted">Загружаем…</p>}
      {view.status === "error" && (
        <div className="row-between">
          <p className="small muted">Нет данных: не удалось загрузить состояние диагностики.</p>
          <button className="btn sm" onClick={() => void load()}>
            Повторить
          </button>
        </div>
      )}
      {v?.kind === "no_site" && (
        <div className="row-between">
          <p className="small muted">Сначала укажите сайт.</p>
          {owner && (
            <Link className="btn sm" to="/connect?step=site">
              Указать сайт
            </Link>
          )}
        </div>
      )}
      {v?.kind === "running" && (
        <p className="small" role="status">
          <Badge>Идет</Badge> Проверяем сайт, обычно это занимает несколько минут. Страница обновится сама.
          {polls.current >= MAX_POLLS ? " Идет дольше обычного: откройте страницу позже." : ""}
        </p>
      )}
      {v?.kind === "waiting" && (
        <div className="row-between">
          <p className="small muted">
            <Badge>Ждет запуска</Badge>{" "}
            {!v.owner
              ? "Диагностика этого адреса еще не запускалась: ее запустит владелец клиента."
              : v.gaveUp
                ? !team ? "Проверка пока не запустилась. Повторим ее сами, когда вы снова откроете «Обзор»." : "Автоматически запустить не получилось (сервер занят, не прошел интервал между проверками или запрос не дошел). Запустите вручную."
                : v.minutes > 0 && data && data.retry_after > 0
                  ? `Запустится сама примерно через ${v.minutes} мин: между проверками одного клиента есть интервал.`
                  : "Запускаем."}
          </p>
          {team && <Link className="btn sm" to="/plan">
            План оптимизации
          </Link>}
        </div>
      )}
      {v?.kind === "ready" && (
        <div className="row-between">
          <p className="small">
            <Badge tone="ok">Готово</Badge>{" "}
            {!team ? "Сайт проверен." : v.items === 0 ? "Замечаний не найдено." : `Найдено пунктов: ${v.items}${v.high > 0 ? `, из них срочных: ${v.high}` : ""}.`} Страниц проверено: {v.checked}.
            {data?.outdated ? " Адрес сайта изменился после проверки." : ""}
          </p>
          {team && <Link className="btn sm" to="/plan">
            Открыть план
          </Link>}
        </div>
      )}
      {v?.kind === "no_data" && (
        <div className="row-between">
          <p className="small muted">Нет данных: {midSentence(v.reason)}. Это не значит, что с сайтом все в порядке или все плохо.{again ? ` ${again}` : ""}</p>
          <Link className="btn sm" to="/plan">
            {owner ? "Повторить в плане" : "Открыть план"}
          </Link>
        </div>
      )}
    </section>
  );
}
