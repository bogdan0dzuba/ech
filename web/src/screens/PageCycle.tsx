import type { PageCycle, PageCycleEdge } from "../api/types";
import { fmtDate } from "../ui/kit";
import { fmtValue } from "./analyticsModel";

const LINKS: Record<NonNullable<PageCycle["links"]>, string> = {
  links_start: "Узнайте, помогают ли здесь внутренние ссылки: начните проверку в «Поставить ссылки».",
  links_wait: "Доведите проверку ссылок до итога: контрольные страницы пока не меняйте.",
  links_on: "Ссылки помогли, это подтвердила контрольная группа: поставьте их на остальные непрочитанные страницы.",
  links_stop: "Новых ссылок пока не ставьте: со ссылками Google прочитал меньше страниц.",
  links_unproven: "Польза ссылок не подтверждена: беритесь за короткие и похожие статьи.",
  links_again: "Проверка ссылок закончилась без итога: ее можно начать заново.",
  google_back: "Google читает и страницы без новых ссылок: ссылок для новых статей ждать не нужно.",
};

const NO_RESULT: PageCycle["links"][] = ["links_start", "links_wait", "links_again"];
const pace = (n: number, links: PageCycle["links"]) => n > 0
  ? `Новых статей за следующие две недели: не больше ${fmtValue(n)}, пока доля страниц в индексе Google мала.`
  : NO_RESULT.includes(links)
    ? "До итога проверки ссылок новых статей лучше не выпускать."
    : "Новых статей в ближайшие две недели лучше не выпускать: доля страниц в индексе Google пока мала.";

const partial = (before: PageCycleEdge, after: PageCycleEdge) => {
  const late = [before, after].map((e, i) => e.checked < e.total && `${i ? "в конце" : "в начале"} про ${fmtValue(e.checked)} из ${fmtValue(e.total)}`).filter(Boolean);
  return late.length > 0 && ` Google ответил не про все страницы: ${late.join(", ")}.`;
};

/** Итог за две недели (Issue #861, #862): что изменилось и что делать дальше. Считает сервер, сам ничего не включает. */
export function PageCycleBlock({ cycle }: { cycle: PageCycle }) {
  const { before, after, topics, links } = cycle;
  const steps = [links && LINKS[links], cycle.pace !== null && pace(cycle.pace, links)].filter((s): s is string => !!s);
  return (
    <section className="stack" data-role="page-cycle" style={{ gap: 6 }}>
      <h3>Итог за две недели, {fmtDate(cycle.from)} – {fmtDate(cycle.to)}</h3>
      <p className="small">
        {before && after
          ? <>Google прочитал страниц: было {fmtValue(before.read)} из {fmtValue(before.total)}, стало {fmtValue(after.read)} из {fmtValue(after.total)}. В индексе: было {fmtValue(before.indexed)}, стало {fmtValue(after.indexed)}.{partial(before, after)}{before.total !== after.total && " Число страниц в карте сайта изменилось: разница «было» и «стало» не только от Google."} Это наблюдение: причину показывает только проверка с контрольной группой.</>
          : <>Сравнить пока не с чем: нужны ответы Google за начало и конец двух недель.</>}
      </p>
      {topics && (topics.raised > 0 || topics.lowered > 0) && (
        <p className="small">План статей от {fmtDate(topics.at)} учел результаты сайта. Групп тем поднято: {fmtValue(topics.raised)}, опущено: {fmtValue(topics.lowered)}.</p>
      )}
      {steps.length > 0 && <div className="small"><b>Что делать дальше</b><ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>{steps.map((s) => <li key={s}>{s}</li>)}</ul></div>}
    </section>
  );
}
