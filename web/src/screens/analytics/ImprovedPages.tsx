import { useApi } from "../../api/context";
import type { ImprovedPage, ImproveNumbers, PageImprove } from "../../api/types";
import { errorText } from "../../errors";
import { fmtDate, plural, useAsync } from "../../ui/kit";

const path = (url: string) => { try { return decodeURI(url.replace(/^https?:\/\/[^/]+/i, "")) || "/"; } catch { return url; } };
const numbers = (n: ImproveNumbers) => `${plural(n.shows, "показ", "показа", "показов")} и ${plural(n.clicks, "клик", "клика", "кликов")}`;

const UNKNOWN: Record<string, string> = {
  few_shows: "Показов после правки мало, судить не по чему.",
  no_numbers: "Google не прислал чисел по этой странице, сравнить не с чем.",
  no_permission: "Сравнивать не стали: правка страниц была выключена.",
  late: "Правку слили в репозитории позже, чем мы ждали: сравнить уже не с чем.",
  unknown: "Сравнить не вышло: осталось неясным, какой заголовок сейчас в записи.",
  site_changed: "Сравнить не вышло: сайт проекта сменили, правка осталась на прежнем.",
  numbers_erased: "Чисел Google больше нет: подключение или проверку страниц выключали.",
};
const STOPPED: Record<string, string> = {
  closed: "Правка не вышла: запрос закрыли в репозитории без слияния.",
  not_live: "Правку внесли, но страница две недели показывает прежний заголовок. Проверьте сборку сайта.",
  pr_old: "Правка не вышла: запрос две недели ждет слияния в репозитории.",
  edited: "Правку внесли, но файл страницы поменяли и после нас. Итог по ней не считаем.",
  unknown: "Сайт два дня не дал проверить правку. Посмотрите заголовок записи на сайте.",
  site_changed: "Сайт проекта сменили, правка осталась на прежнем.",
  no_right: "Правка не вышла: на сайте сняли отметку, которая разрешает Echo AI менять записи.",
  rolled_back: "Прежний заголовок вернули вручную.",
};

/** Запись WordPress: только заголовок, без репозитория и файла. */
function postText(p: ImprovedPage): string | null {
  if (p.status === "applying") return "Новый заголовок отправили на сайт, ждем, когда он появится на странице.";
  if (p.reason === "not_live") return "Сайт неделю показывал посетителям прежний заголовок, возвращаем его и в самой записи.";
  if (p.status === "returning") return "Стало хуже, возвращаем прежний заголовок.";
  if (p.status === "done" && p.returned) return p.result === "worse" ? "Стало хуже, вернули прежний заголовок." : "Вернули прежний заголовок.";
  if (p.status === "done" && p.reason === "not_returned") return `${p.result === "worse" ? "Стало хуже, но вернуть" : "Вернуть"} прежний заголовок само не вышло: заголовок или адрес записи изменили после нас, сайт не отвечал или нет разрешения.`;
  return null;
}

/** Что стало со страницей: словами и без вывода, которого числа не доказывают. */
export function improveText(p: ImprovedPage, running = true): string {
  if (!running && p.status === "returning") return "Прежний заголовок пока не вернули: улучшение страниц приостановлено.";
  if (!running && p.status === "applying") return "Новый заголовок отправили. Появился ли он на сайте, пока не проверяем: улучшение страниц приостановлено.";
  const post = p.wordpress ? postText(p) : null;
  if (post) return post;
  if (p.status === "applying") return "Правку отправили в репозиторий, ждем, когда новый заголовок появится на сайте.";
  if (p.status === "watching" && !running) return `На сайте с ${fmtDate(p.applied_at)}. Сравнение чисел сейчас приостановлено.`;
  if (p.status === "watching") return `На сайте с ${fmtDate(p.applied_at)}. ${p.due_at ? `Что это дало, посчитаем после ${fmtDate(p.due_at)}.` : "Без разрешения на правку страниц показы и клики не сравниваем."}`;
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
function summary({ counts: c, running }: PageImprove): string {
  const parts = [c.better && `нажимают чаще: ${c.better}`, c.returned && `вернули прежний: ${c.returned}`, c.waiting && `${running ? "ждем чисел" : "сравнение приостановлено"}: ${c.waiting}`].filter(Boolean);
  return `${plural(c.total, "страница", "страницы", "страниц")}${parts.length ? `, ${parts.join(", ")}` : ""}.`;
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
  const left = data.personal > 0 && <p className="small muted">Оставили без изменений: {plural(data.personal, "страница", "страницы", "страниц")}, где в заголовке или описании имя, телефон или почта. Нейросети их не передаем. Название с именем считается тоже.</p>;
  if (!items.length) {
    if (!data.enabled) return null;
    return <div data-role="improved"><p className="small">{!data.running ? "Улучшение страниц сейчас приостановлено: сами ничего не меняем." : !data.numbers ? "Слабые страницы находим по числам Google. Проверка страниц выключена, поэтому сами ничего не меняем." : data.preparing ? "Собираем тексты для новых заголовков. Пока ни одной страницы не меняли." : "Слабые страницы улучшаем сами. Пока ни одной не меняли: подходящих сейчас нет."}</p>{left}</div>;
  }
  return (
    <div className="stack" data-role="improved">
      <p><b>Заголовки улучшили сами:</b> {summary(data)}</p>
      <details>
        <summary>Что было и что стало</summary>
        <ul className="stack small" style={{ margin: "8px 0 0", paddingLeft: 18 }}>
          {items.map((p) => (
            <li key={p.id} style={{ overflowWrap: "anywhere" }}>
              <a href={p.url} target="_blank" rel="noopener noreferrer">{path(p.url)}</a>
              {p.before_title !== p.after_title && <div>Было: {p.before_title}. Стало: <b>{p.after_title}</b></div>}
              {p.before_description !== p.after_description && <div className="muted">Описание было: {p.before_description ?? "не задано"}. Стало: {p.after_description ?? "не задано"}</div>}
              <div>{improveText(p, data.running)}</div>
              {p.before && p.after && <div className="muted">Google за 28 дней: до правки {numbers(p.before)}, после {numbers(p.after)}.</div>}
            </li>
          ))}
        </ul>
        <p className="small muted" style={{ marginTop: 8 }}>Меняем только заголовок{items.every((p) => p.wordpress) ? "" : " и описание"}, текст и адрес страницы прежние. Числа из Google Search Console: 28 дней до правки и 28 дней, начиная со второй недели после нее.</p>
      </details>
      {left}
    </div>
  );
}
