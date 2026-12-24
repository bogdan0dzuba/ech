import { useApi } from "../../api/context";
import type { ImprovedPage, ImproveNumbers, PageImprove } from "../../api/types";
import { errorText } from "../../errors";
import { fmtDate, plural, useAsync } from "../../ui/kit";

const path = (url: string) => { try { return decodeURI(url.replace(/^https?:\/\/[^/]+/i, "")) || "/"; } catch { return url; } };
const numbers = (n: ImproveNumbers) => `${plural(n.shows, "показ", "показа", "показов")} и ${plural(n.clicks, "клик", "клика", "кликов")}`;

const UNKNOWN: Record<string, string> = {
  few_shows: "Показов после правки мало, судить не по чему.",
  no_numbers: "Google не прислал чисел по этой странице, сравнить не с чем.",
  numbers_erased: "Чисел Google больше нет: подключение или проверку страниц выключали.",
};
const STOPPED: Record<string, string> = {
  closed: "Правка не вышла: запрос закрыли в репозитории без слияния.",
  not_live: "Правку внесли, но страница две недели показывает прежний заголовок. Проверьте сборку сайта.",
  pr_old: "Правка не вышла: запрос две недели ждет слияния в репозитории.",
  edited: "Правку внесли, но файл страницы поменяли и после нас. Итог по ней не считаем.",
};

/** Что стало со страницей: словами и без вывода, которого числа не доказывают. */
export function improveText(p: ImprovedPage): string {
  if (p.status === "applying") return "Правку отправили в репозиторий, ждем, когда новый заголовок появится на сайте.";
  if (p.status === "watching") return `На сайте с ${fmtDate(p.applied_at)}. Что это дало, посчитаем после ${fmtDate(p.due_at)}.`;
  if (p.status === "returning") return "Стало хуже, возвращаем прежние заголовок и описание.";
  if (p.status === "stopped") return STOPPED[p.reason ?? ""] ?? "Правка не дошла до сайта.";
  if (p.result === "worse") return p.returned ? "Стало хуже, вернули прежние заголовок и описание." : "Стало хуже, но вернуть прежнее само не вышло: файл страницы изменился или нет разрешения.";
  if (p.returned) return "Вернули прежние заголовок и описание.";
  if (!p.result && p.reason === "not_returned") return "Прежние заголовок и описание вернуть не вышло: файл страницы изменился или нет разрешения.";
  if (p.result === "better") return p.reason === "no_control" ? "Нажимают чаще. Похожих страниц для сравнения не было, поэтому это наблюдение, а не доказанный вклад правки." : "Нажимают чаще, чем на такие же страницы без правки.";
  if (p.result === "same") return p.reason === "position" ? "Нажимают чаще, но и место в выдаче стало выше: что из этого помогло, не понять." : "Заметной разницы нет.";
  return UNKNOWN[p.reason ?? ""] ?? "Сравнить не вышло: страницу потом меняли еще раз.";
}

/** Сколько страниц с каким исходом: одна страница в одном числе. */
function summary(items: ImprovedPage[]): string {
  const live = items.filter((p) => p.status !== "applying" && p.status !== "stopped");
  const count = (f: (p: ImprovedPage) => boolean) => live.filter(f).length;
  const back = count((p) => p.returned || p.status === "returning");
  const better = count((p) => !p.returned && p.result === "better"), wait = count((p) => p.status === "watching" && !p.returned);
  const parts = [better && `нажимают чаще: ${better}`, back && `вернули прежний: ${back}`, wait && `ждем чисел: ${wait}`].filter(Boolean);
  return `${plural(live.length, "страница", "страницы", "страниц")}${parts.length ? `, ${parts.join(", ")}` : ""}.`;
}

/** Улучшение страниц без человека (Issue #1605): что Echo AI изменил сам и что это дало. */
export function ImprovedPages() {
  const api = useApi();
  const q = useAsync(() => api.getPageImprove(), [api]);
  if (q.status === "loading") return null;
  if (q.status === "error") return <p className="small muted">Что мы улучшили сами, не загрузилось: {errorText(q.error)}</p>;
  return <Improved data={q.data} />;
}

function Improved({ data }: { data: PageImprove }) {
  const { items } = data;
  if (!items.length) {
    if (!data.enabled) return null;
    return <p className="small" data-role="improved">{!data.numbers ? "Слабые страницы находим по числам Google. Проверка страниц выключена, поэтому сами ничего не меняем." : data.preparing ? "Собираем тексты для новых заголовков. Пока ни одной страницы не меняли." : "Слабые страницы улучшаем сами. Пока ни одной не меняли: подходящих сейчас нет."}</p>;
  }
  return (
    <div className="stack" data-role="improved">
      <p><b>Заголовки улучшили сами:</b> {summary(items)}</p>
      <details>
        <summary>Что было и что стало</summary>
        <ul className="stack small" style={{ margin: "8px 0 0", paddingLeft: 18 }}>
          {items.map((p) => (
            <li key={p.id} style={{ overflowWrap: "anywhere" }}>
              <a href={p.url} target="_blank" rel="noopener noreferrer">{path(p.url)}</a>
              {p.before_title !== p.after_title && <div>Было: {p.before_title}. Стало: <b>{p.after_title}</b></div>}
              {p.before_description !== p.after_description && <div className="muted">Описание было: {p.before_description ?? "не задано"}. Стало: {p.after_description ?? "не задано"}</div>}
              <div>{improveText(p)}</div>
              {p.before && p.after && <div className="muted">Google за 28 дней: до правки {numbers(p.before)}, после {numbers(p.after)}.</div>}
            </li>
          ))}
        </ul>
        <p className="small muted" style={{ marginTop: 8 }}>Меняем только заголовок и описание, текст и адрес страницы прежние. Числа из Google Search Console: 28 дней до правки и 28 дней, начиная со второй недели после нее.</p>
      </details>
    </div>
  );
}
