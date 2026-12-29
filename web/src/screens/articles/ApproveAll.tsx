import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import { ApiRequestError, type ArticleDetail, type ArticleSummary } from "../../api/types";
import { errorText } from "../../errors";
import { plural, toast } from "../../ui/kit";

const titles = (list: ArticleDetail[]) => list.map((a, i) => <span key={a.id}>{i > 0 && ", "}<Link to={`/articles/${a.id}`}>{a.title}</Link></span>);

/** Почему статья осталась без согласия. unknown: ответа нет, решение могло записаться. */
function failure(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (e.code === "stale_version") return "текст изменился, прочитайте новую версию";
    if (e.code === "not_decidable" || e.code === "withdrawn") return "решения уже не ждет";
    if (e.code === "work_unavailable") return "согласование сейчас недоступно, работа по сайту остановлена";
    if (e.status === 0 || e.status >= 500) return "ответа нет, проверьте статус в списке";
  }
  return errorText(e);
}

/** Вход, права, пауза и тариф одинаковы для всех статей: остальные не перебираем. */
const stops = (e: unknown) => e instanceof ApiRequestError && (e.status === 401 || e.status === 403 || e.code === "work_unavailable");

/**
 * Согласовать разом все статьи, которые ждут владельца. Решение то же, что у кнопки «Утвердить» в статье: по каждой отдельно и
 * по той версии, которая была в кабинете на момент вопроса. Статьи о медицине, праве, финансах и безопасности не согласуем, их
 * нужно прочитать (решение 33), а статьи без отметки о теме называем до согласия (решение 1277, п. 8).
 * hidden: часть этих статей сейчас скрыта поиском или статусом, вопрос говорит об этом.
 * onDone получает сообщение о том, что не вышло: список после решений загружается заново, и сам компонент исчезает.
 */
export function ApproveAll({ items, hidden, onDone }: { items: ArticleSummary[]; hidden?: boolean; onDone: (problem: string | null) => void }) {
  const api = useApi();
  const [list, setList] = useState<ArticleDetail[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [step, setStep] = useState<number | null>(null);
  // открыли другой сайт или экран: оставшиеся статьи уже не этого экрана, перебор прекращаем
  const shown = useRef(true);
  useEffect(() => {
    shown.current = true;
    return () => void (shown.current = false);
  }, []);

  async function prepare() {
    setLoading(true);
    try {
      setList((await Promise.all(items.map((a) => api.getArticle(a.id)))).filter((a) => a.status === "in_review" && !a.auto_accept));
    } catch (e) {
      onDone(`Не удалось открыть статьи. ${errorText(e)}`);
    } finally {
      setLoading(false);
    }
  }

  const offers = (list ?? []).filter((a) => a.site_draft?.offer); // два текста на выбор: какой выйдет, решают в статье
  const ready = (list ?? []).filter((a) => !a.sensitive && !a.site_draft?.offer);
  const sensitive = (list ?? []).filter((a) => a.sensitive && !a.site_draft?.offer);
  const unmarked = ready.filter((a) => a.topic_unmarked);

  async function run() {
    const failed: string[] = [];
    let done = 0;
    for (const [i, a] of ready.entries()) {
      if (!shown.current) break;
      setStep(i + 1);
      try {
        await api.decideArticle(a.id, { decision: "approve", content_sha256: a.content_sha256 });
        done += 1;
      } catch (e) {
        // сайт сменили, пока ждали ответа, но решение записано: это согласованная статья, а не отказ
        if (e instanceof ApiRequestError && e.code === "project_changed_done") {
          done += 1;
          break;
        }
        failed.push(`«${a.title}»: ${failure(e)}`);
        if (stops(e)) break;
      }
    }
    // сообщение об отказах показывает список, а он уже закрыт: говорим всплывающей строкой, даже если статья была последней
    if (!shown.current && done < ready.length) return void toast(`Согласовано ${done} из ${ready.length}, остальные проверьте в «Статьях»`);
    if (done) toast(`Согласовано: ${plural(done, "статья", "статьи", "статей")}`);
    onDone(failed.length ? `Согласовано ${done} из ${ready.length}. ${failed.map((f) => f.replace(/\.$/, "")).join("; ")}.` : null);
  }

  if (!list) {
    return items.length === 0 ? null
      : <button className="btn primary sm" disabled={loading} onClick={() => void prepare()}>Согласовать все ({items.length})</button>;
  }
  return (
    <div className="article-ask">
      {ready.length > 0 && <p className="small">Вы согласуете {plural(ready.length, "статью", "статьи", "статей")}, не открывая. После этого они идут в публикацию.{hidden && " Сюда входят и статьи, которых сейчас нет в списке: их скрыл поиск или статус."}</p>}
      {unmarked.length > 0 && <p className="small">Тема не отмечена, проверьте, нет ли здесь медицины, права, финансов или безопасности: {titles(unmarked)}.</p>}
      {sensitive.length > 0 && <p className="small">Медицина, право, финансы или безопасность, откройте и согласуйте отдельно: {titles(sensitive)}.</p>}
      {offers.length > 0 && <p className="small">Есть новый вариант текста, откройте и выберите, какой оставить: {titles(offers)}.</p>}
      {list.length === 0 && <p className="small">Статьи уже не ждут решения.</p>}
      {step !== null && <p className="small muted" role="status">Не закрывайте «Статьи», пока идет согласование: после ухода остальные останутся ждать.</p>}
      <div className="row">
        {ready.length > 0 && <button className="btn primary sm" disabled={step !== null} onClick={() => void run()}>{step === null ? "Да, согласовать" : `Согласуем ${step} из ${ready.length}`}</button>}
        <button className="btn ghost sm" disabled={step !== null} onClick={() => (list.length ? setList(null) : onDone(null))}>{ready.length ? "Отмена" : "Закрыть"}</button>
      </div>
    </div>
  );
}
