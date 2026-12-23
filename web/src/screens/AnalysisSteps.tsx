import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { stageLink, stageText, STAGE_TITLE, STATE_LABEL, STATE_TONE } from "../analysis";
import { useApi } from "../api/context";
import type { AnalysisStage, AnalysisState } from "../api/types";
import { Badge, sentence } from "../ui/kit";
import { withContact } from "../ui/contact";
import { useSetupWhy } from "./setupWhy";

const POLL_MS = 15000;
const MAX_POLLS = 40; // 10 минут: дальше состояние обновится при следующем открытии

const SOURCES = ["sources_none", "sources_partial", "sources_waiting"];

/** Какого источника Яндекса ждет этап: пока его ведет «Настройка сайта», строка говорит ее шаг, а не «подключите» (Issue #1206, замечание 40). */
function stopOf(s: AnalysisStage): { key: string; reason: string } | null {
  if (s.reason === "wm_not_connected") return { key: "search", reason: "host_not_selected" };
  if (!SOURCES.includes(s.reason ?? "")) return null;
  // Счетчик не выбран: говорим о нем. Его выбирает человек: действуют прежние слова, шаг Вебмастера их не заслоняет
  return s.detail.metrika === "todo" ? { key: "goals", reason: "counter_not_selected" } : { key: "search", reason: "host_not_selected" };
}

type Load = { status: "loading" } | { status: "error" } | { status: "ready"; data: AnalysisState };

/** Блок «Главной»: что Echo AI уже изучил о бизнесе и сайте (решение 958). Этапы запускает сервер сам, без ожидания
 * подключения блога; блок только показывает их состояние и, где нужно, ведет туда, где клиент делает свой шаг. */
export default function AnalysisSteps() {
  const api = useApi();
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

  const setupWhy = useSetupWhy((data?.stages ?? []).flatMap((s) => stopOf(s) ?? []));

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
            const stop = stopOf(s);
            const why = stop && setupWhy(stop);
            const link = why ?? stageLink(s);
            const state = why?.self && s.state === "action" ? "waiting" : s.state;
            return (
              <li key={s.key} className="row-between" data-stage={s.key} data-state={state}>
                <p className="small">
                  <Badge tone={STATE_TONE[state]}>{STATE_LABEL[state]}</Badge> <strong>{STAGE_TITLE[s.key]}.</strong> {withContact(why ? sentence(why.note) : stageText(s))}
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
