import { useState } from "react";
import { useApi } from "../../api/context";
import type { PostChannel, PostFormat, PostResult } from "../../api/types";
import { errorText } from "../../errors";
import { ErrorState, fmtDate, plural, useAsync } from "../../ui/kit";
import { fmtValue } from "../analyticsModel";
import { CHANNEL } from "../PublishingCard";

export const FORMAT: Record<PostFormat, string> = {
  oshibka: "Разбор ошибки", chek: "Чек-лист", vopros: "Вопрос и ответ", vybor: "Что выбрать", primer: "Готовый пример",
};
const FIRST = 5;

const average = (n: number) => n.toLocaleString("ru-RU", { maximumFractionDigits: 1 });
const names = (c: PostChannel, state: "more" | "less") => c.formats.filter((f) => f.state === state).map((f) => {
  const n = c.basis && f[c.basis];
  return `«${FORMAT[f.format]}»${n == null ? "" : ` (${c.basis === "visits" ? "переходов" : "просмотров"} в среднем ${average(n)} на пост)`}`;
}).join(", ");

function Verdict({ c, min }: { c: PostChannel; min: number }) {
  const more = names(c, "more");
  const less = names(c, "less");
  if (more || less) {
    return <p>{more && <>Лучший отклик у формата {more}: берем чаще. </>}{less && <>Самый слабый отклик у формата {less}: берем реже.</>}</p>;
  }
  return <p className="small">{c.basis ? "Заметной разницы между форматами пока нет: чередуем все." : `Какой формат лучше, судить рано: нужно хотя бы ${plural(min, "пост", "поста", "постов")} одного формата, столько же остальных и заметное число переходов или просмотров. Пока чередуем все.`}</p>;
}

/** Число, «рано» или прочерк: пустое это «нет данных», а не ноль. */
const cell = (n: number | null, early: boolean) => (n !== null ? fmtValue(n) : early ? <span className="muted">рано</span> : <span className="muted" title="Нет данных">–</span>);
const talk = (p: PostResult) => [
  [p.reactions, "реакция", "реакции", "реакций"], [p.comments, "комментарий", "комментария", "комментариев"], [p.reposts, "пересылка", "пересылки", "пересылок"],
].filter((x): x is [number, string, string, string] => typeof x[0] === "number" && x[0] > 0).map(([n, a, b, c]) => plural(n, a, b, c)).join(", ");

function Channel({ c, min }: { c: PostChannel; min: number }) {
  const [all, setAll] = useState(false);
  const shown = all ? c.posts : c.posts.slice(0, FIRST);
  return (
    <div className="stack" style={{ gap: 8 }} data-channel={c.channel}>
      <h3>{CHANNEL[c.channel] ?? c.channel}</h3>
      <Verdict c={c} min={min} />
      <div className="table-wrap cards-sm">
        <table className="t an-table t-cards dense">
          <thead><tr><th>Пост</th><th>Формат</th><th className="r">Просмотры</th><th className="r">Переходы на сайт</th><th>Отклик</th></tr></thead>
          <tbody>
            {shown.map((p) => (
              <tr key={`${p.day} ${p.title}`}>
                <td className="card-title">{p.url ? <a href={p.url} target="_blank" rel="noopener noreferrer">{p.title}</a> : p.title}<div className="small muted">{fmtDate(p.day)}</div></td>
                <td data-label="Формат">{p.format ? FORMAT[p.format] : "Анонс статьи"}</td>
                <td className="r" data-label="Просмотры">{cell(p.views, p.waiting)}</td>
                <td className="r" data-label="Переходы на сайт">{cell(p.visits, p.visits_waiting)}</td>
                <td data-label="Отклик">{talk(p) || <span className="muted">–</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {c.posts.length > shown.length && <div><button type="button" className="btn sm" onClick={() => setAll(true)}>Показать еще {c.posts.length - shown.length}</button></div>}
    </div>
  );
}

/** «Посты в соцсетях»: отклик каждого поста и какой формат берем чаще (Issue #1131). Постов не было: блока нет. */
export function PostResults() {
  const api = useApi();
  const q = useAsync(() => api.getPostResults(), [api]);
  if (q.status === "error") return <ErrorState title="Отклик на посты не загрузился" hint={errorText(q.error)} onRetry={q.retry} />;
  if (q.status === "loading" || q.data.channels.length === 0) return null;
  const { channels, age_days, min_posts, next } = q.data;
  return (
    <section className="card stack" aria-labelledby="posts-h" data-role="post-results">
      <h2 id="posts-h" className="an-h">Посты в соцсетях: какой формат работает лучше</h2>
      {channels.map((c) => <Channel key={c.channel} c={c} min={min_posts} />)}
      <p className="small muted">Просмотры и отклик снимаем один раз, через {plural(age_days, "день", "дня", "дней")} после выхода, иначе посты не сравнить. Переходы за эти же дни появляются на пару дней позже: Метрика их досчитывает. Форматы пересчитываем по понедельникам, следующий раз {fmtDate(next)}. Переходы из Дзена, если он повторяет канал Telegram, входят в число Telegram.</p>
    </section>
  );
}
