import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { stageLink, stageText, STAGE_TITLE, STATE_LABEL, STATE_TONE } from "../analysis";
import { useApi } from "../api/context";
import type { AnalysisState } from "../api/types";
import { Badge } from "../ui/kit";
import { withContact } from "../ui/contact";

const POLL_MS = 15000;
const MAX_POLLS = 40; // 10 минут: дальше состояние обновится при следующем открытии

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
            const link = stageLink(s);
            return (
              <li key={s.key} className="row-between" data-stage={s.key} data-state={s.state}>
                <p className="small">
                  <Badge tone={STATE_TONE[s.state]}>{STATE_LABEL[s.state]}</Badge> <strong>{STAGE_TITLE[s.key]}.</strong> {withContact(stageText(s))}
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
