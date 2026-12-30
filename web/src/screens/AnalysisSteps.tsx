import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { stageLink, stageText, stageView, STAGE_TITLE } from "../analysis";
import { useApi } from "../api/context";
import { useSessionOptional } from "../auth/session";
import { googleVisible } from "../google";
import { isOwner, isSeat, isTeam } from "../roles";
import type { AnalysisStage, AnalysisState } from "../api/types";
import { Badge, sentence } from "../ui/kit";
import { withContact } from "../ui/contact";
import { type SetupWhy, useSetupWhy } from "./setupWhy";

const POLL_MS = 15000;
const MAX_POLLS = 40; // 10 минут: дальше состояние обновится при следующем открытии

const SOURCES = ["sources_none", "sources_partial", "sources_no_numbers", "sources_waiting"];

type Stop = { key: string; reason: string };
const COUNTER: Stop = { key: "goals", reason: "counter_not_selected" };
const HOST: Stop = { key: "search", reason: "host_not_selected" };

/** Каких источников Яндекса ждет этап: пока его ведет «Настройка сайта», строка говорит ее шаг, а не «подключите» (Issue #1206, замечание 40). */
function stopsOf(s: AnalysisStage): Stop[] {
  if (s.reason === "wm_not_connected") return [HOST];
  if (!SOURCES.includes(s.reason ?? "")) return [];
  // Доступ к Метрике потерян: это важнее шага Вебмастера, действуют прежние слова
  if (["problem", "reauth"].includes(String(s.detail.metrika))) return [];
  return s.detail.metrika === "todo" ? [COUNTER, HOST] : [HOST];
}

/** Главный источник первый: его ведет не настройка, значит действуют прежние слова. Шаг человека важнее того, что делаем мы. */
function whyOf(s: AnalysisStage, setupWhy: (s: Stop) => SetupWhy | null): SetupWhy | null {
  const [main, ...rest] = stopsOf(s).map(setupWhy);
  return main?.self ? (rest.find((w) => w && !w.self) ?? main) : (main ?? null);
}

type Load = { status: "loading" } | { status: "error" } | { status: "ready"; data: AnalysisState };

/** Блок «Главной»: что Echo AI уже изучил о бизнесе и сайте (решение 958). Этапы запускает сервер сам, без ожидания
 * подключения блога; блок только показывает их состояние и, где нужно, ведет туда, где клиент делает свой шаг. */
export default function AnalysisSteps() {
  const api = useApi();
  const session = useSessionOptional();
  // Google в кабинете не предлагается и не подключен: заголовок этапа его не называет (#783)
  const me = session?.state.status === "ready" ? session.state.me : null;
  const noGoogle = me !== null && !googleVisible(me);
  const who = { seat: me !== null && isSeat(me), owner: me !== null && isOwner(me) && !me.support, team: me !== null && isTeam(me) };
  const [view, setView] = useState<Load>({ status: "loading" });
  const polls = useRef(0);

  const load = useCallback(
    () =>
      api.getAnalysis().then(
        (data) => setView({ status: "ready", data }),
        () => setView((v) => (v.status === "ready" ? v : { status: "error" })),
      ),
    [api],
  );

  useEffect(() => {
    void load();
  }, [load]);

  const data = view.status === "ready" ? view.data : null;
  const moving = !!data?.stages.some((s) => s.state === "running" || s.state === "queued");
  useEffect(() => {
    if (!moving || polls.current >= MAX_POLLS) return;
    const t = setTimeout(() => {
      polls.current += 1;
      void load();
    }, POLL_MS);
    return () => clearTimeout(t);
  }, [view, moving, load]);

  const setupWhy = useSetupWhy((data?.stages ?? []).flatMap(stopsOf));

  // Пока ответа нет или этапов нет, блок не занимает место на Главной (там свои «Загружаем…» и «Нет данных»).
  if (view.status === "loading" || (data && data.stages.length === 0)) return null;

  return (
    <section className="sec stack" aria-labelledby="analysis-h" data-testid="analysis-steps">
      <div className="panel-title">
        <h2 id="analysis-h">Что Echo AI уже изучил</h2>
      </div>
      {view.status === "error" && (
        <div className="row-between">
          <p className="small muted">Нет данных: не удалось загрузить ход анализа.</p>
          <button className="btn sm" onClick={() => void load()}>
            Повторить
          </button>
        </div>
      )}
      {data && data.stages.length > 0 && (
        <ul className="stack" style={{ listStyle: "none", padding: 0, margin: 0 }}>
          {data.stages.map((s) => {
            const why = whyOf(s, setupWhy);
            const shown = stageView(s, who, why?.self && s.state === "action" ? "waiting" : s.state);
            const link = shown.link ? why ?? stageLink(s) : null;
            const state = shown.state;
            return (
              <li key={s.key} className="row-between" data-stage={s.key} data-state={state}>
                <p className="small">
                  <Badge tone={shown.badge.tone}>{shown.badge.label}</Badge> <strong>{noGoogle && s.key === "sources" ? "Данные Яндекса" : STAGE_TITLE[s.key]}.</strong> {withContact(shown.note ?? (why ? sentence(why.note) : stageText(s)))}
                </p>
                {link && (
                  <Link className="btn sm" to={link.to}>
                    {link.label}
                  </Link>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {data && data.candidates.length > 0 && (
        <p className="small muted" style={{ overflowWrap: "anywhere" }}>
          Сайты из ответов нейросетей по вашей теме (это кандидаты, не проверенные конкуренты): {data.candidates.map((c) => c.host).join(", ")}.
        </p>
      )}
    </section>
  );
}
