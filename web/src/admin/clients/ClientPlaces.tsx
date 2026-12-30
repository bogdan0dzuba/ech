import { useEffect, useState } from "react";
import type { Abroad, AiPlaces, ServicePages } from "../../api/aiInsights";
import { useApi } from "../../api/context";
import { errorText } from "../../errors";
import { fmtDate, plural } from "../../ui/kit";
import { abroadText, askedText, CARD_TEXT, gapRows, letterText, pageName, placeGroups, priceText, serviceRows, type PlaceGroup, type PlaceRow, type ServiceRow } from "./placesModel";
import "./ClientPlaces.css";

/** Сразу видно столько строк, остальные по кнопке. */
const SHOWN = 5;
/** Автора и страницу конкурента надо открыть, поэтому у них видны сами страницы, а не только сайт. */
const BY_PAGE = ["ask", "rival"];

/** Откуда нейросети берут ответы по теме клиента и что с этим сделать. Замеров не запускает, клиенту не показывается. */
export function ClientPlaces({ id, name, company, onClose }: { id: string; /** Сайт клиента для показа. */ name: string; /** Название, если оно не повторяет сайт. */ company: string | null; onClose: () => void }) {
  const api = useApi();
  const [data, setData] = useState<AiPlaces | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    api.getAiPlaces(id).then((d) => { if (active) setData(d); }).catch((e: unknown) => { if (active) setError(errorText(e)); });
    return () => { active = false; };
  }, [api, id, attempt]);

  const copy = async (text: string) => {
    try { await navigator.clipboard.writeText(text); setSaid("Текст скопирован."); } catch { setSaid("Скопировать не вышло: браузер не дал доступ к буферу."); }
  };
  const cardButton = <button type="button" className="btn sm" onClick={() => void copy(CARD_TEXT)}>Скопировать инструкцию клиенту</button>;
  const letterButton = <button type="button" className="btn sm" onClick={() => void copy(letterText(company, name))}>Скопировать письмо автору</button>;

  return (
    <section className="site-plan cl-places" aria-label={`Где появиться ${name}`}>
      {!data && !error && <p role="status">Смотрим ответы нейросетей…</p>}
      {data?.abroad && <ClosedAbroad abroad={data.abroad} site={name} copy={(text) => void copy(text)} />}
      {data && (data.answers > 0 ? <Measured data={data} card={cardButton} letter={letterButton} /> : <NotMeasured data={data} card={cardButton} letter={letterButton} />)}
      {data && <Services data={data.services} site={name} copy={(text) => void copy(text)} />}
      {said && <p className="small" role="status">{said}</p>}
      {error && <div className="err" role="alert">{error}</div>}
      <div className="row">
        {error && <button type="button" className="btn sm" onClick={() => { setError(null); setAttempt((n) => n + 1); }}>Повторить</button>}
        <button type="button" className="btn ghost sm" onClick={onClose}>Закрыть</button>
      </div>
    </section>
  );
}

/** Иначе все остальное на экране зря: ChatGPT и Perplexity сайт не прочитают. Подозрение, поэтому сначала проверить. */
function ClosedAbroad({ abroad, site, copy }: { abroad: Abroad; site: string; copy: (text: string) => void }) {
  return (
    <section className="cl-places-group">
      <h3>Похоже, сайт не открывается из-за границы</h3>
      <p className="small">С {fmtDate(abroad.since)} Google ни разу не смог открыть главную страницу, проверяли {plural(abroad.days, "день", "дня", "дней")}. {abroad.opened_on ? `У нас сайт открылся ${fmtDate(abroad.opened_on)}.` : "Сами мы его с тех пор не открывали, сначала проверьте, открывается ли он у вас."} Если хостинг не пускает зарубежные адреса, ChatGPT и Perplexity сайт тоже не прочитают. Это подозрение, точно скажет хостинг.</p>
      <div className="row"><button type="button" className="btn sm" onClick={() => copy(abroadText(site))}>Скопировать вопрос хостингу</button></div>
    </section>
  );
}

const inAnswers = (n: number) => plural(n, "ответе", "ответах", "ответах");
type Buttons = { data: AiPlaces; card: React.ReactNode; letter: React.ReactNode };

/** Ответов нет: сайтов по теме клиента не знаем, но три дела нужны всем. Замер мог быть, но по прежним вопросам. */
function NotMeasured({ data, card, letter }: Buttons) {
  return <>
    <p>{data.approved ? "Полных ответов нейросетей на нынешние вопросы по теме клиента пока нет" : "Вопросы нейросетям для этого клиента еще не утверждены"}, поэтому сайтов по его теме не знаем. Начните с того, что помогает всем:</p>
    <ol className="cl-places-start">
      <li><b>Карточка на Яндекс Картах и в 2ГИС.</b> Услуги с ценами, фото, ссылка на сайт. {card}</li>
      <li><b>Страница каждой главной услуги.</b> С ценой «от» и городом, список ниже. Со страницы услуги Алиса называет саму компанию намного чаще, чем со статьи.</li>
      <li><b>Чужие подборки по теме клиента.</b> Найдите их в Яндексе и с согласия клиента попросите авторов добавить компанию. {letter}</li>
    </ol>
  </>;
}

const ServiceName = ({ row }: { row: ServiceRow }) => (row.url ? <><Out url={row.url}>{row.name}</Out> <small className="muted">«{row.title}»</small></> : <b>{row.name}</b>);

/** Есть ли у услуг клиента своя страница с ценой. От замера не зависит: видно и до первого. */
function Services({ data, site, copy }: { data: ServicePages | null; site: string; copy: (text: string) => void }) {
  const { todo, ready } = data ? serviceRows(data) : { todo: [], ready: [] }, ask = data && priceText(data, site);
  return (
    <section className="cl-places-group">
      <h3>Страницы услуг на сайте клиента</h3>
      {!data ? <p className="small muted">Не удалось прочитать. Закройте и откройте экран еще раз.</p>
        : data.source === "none" ? <p className="small muted">Списка услуг нет ни в анкете, ни на сайте.</p>
        : data.pages === "none" ? <p className="small muted">Страницы сайта еще не прочитаны, проверить не по чему.</p>
        : <>
          <p className="small muted">У главной услуги нужна своя страница: что входит, цена «от», город.{data.source === "site" && " В анкете списка услуг нет, поэтому они взяты с сайта."}{data.why && ` Список страниц неполный: ${data.why}.`}</p>
          {todo.length > 0 && <Rows rows={todo} keyOf={(r) => r.name}>{(r) => <><ServiceName row={r} />: <small className="muted">{r.what}.</small></>}</Rows>}
          {ready.length > 0 && <><p className="small">Страница с ценой есть. Если по заголовку это статья, нужна отдельная страница услуги:</p><Rows rows={ready} keyOf={(r) => r.name}>{(r) => <ServiceName row={r} />}</Rows></>}
          <p className="small muted">{data.prices_on ? `Цены на сайте читали ${fmtDate(data.prices_on)}, не на всех страницах. Перед письмом клиенту откройте страницу и проверьте.` : "Цены на сайте прочитать не удалось или их еще не читали."}</p>
          {ask && <div className="row"><button type="button" className="btn sm" onClick={() => copy(ask)}>Скопировать просьбу о ценах</button></div>}
        </>}
    </section>
  );
}

function Measured({ data, card, letter }: Buttons) {
  const { groups, closed } = placeGroups(data.sites), gaps = gapRows(data.gaps);
  return <>
    <p>{askedText(data.asked)}: {plural(data.answers, "полный ответ", "полных ответа", "полных ответов")} на вопросы по теме клиента. {data.own > 0 ? `Его сайт среди источников в ${inAnswers(data.own)}.` : "Его сайта среди источников нет."}</p>
    {groups.length + closed.length === 0 && <p className="small">Других сайтов среди источников нет.</p>}
    {data.total > data.sites.length && <p className="small muted">Показаны самые частые: {data.sites.length} из {data.total}.</p>}
    {groups.map((g) => <Group key={g.kind} group={g}>{g.kind === "card" ? card : g.kind === "ask" ? letter : null}</Group>)}
    <section className="cl-places-group">
      <h3>Назвали конкурентов, а клиента нет</h3>
      {gaps.length > 0
        ? <Rows rows={gaps} keyOf={(r) => r.question}>{(r) => <>{r.question} <small className="muted">{r.competitors.join(", ")}. {r.systems.join(", ")}.</small></>}</Rows>
        : <p className="small muted">{data.rivals > 0 ? "Таких ответов нет." : "Конкурентов в списке клиента нет, поэтому сравнить не с кем."}</p>}
    </section>
    {closed.length > 0 && <p className="small muted">Сюда компанию не добавить: {closed.join(", ")}.</p>}
    <p className="xs muted">Это ответы на наши контрольные вопросы, а не место в рейтинге: в другой раз нейросеть может ответить иначе.</p>
  </>;
}

function Group({ group, children }: { group: PlaceGroup; children: React.ReactNode }) {
  return (
    <section className="cl-places-group">
      <h3>{group.title}</h3>
      <p className="small muted">{group.what}</p>
      <Rows rows={group.rows} keyOf={(r) => r.key}>{(r) => <Place row={r} byPage={BY_PAGE.includes(group.kind)} />}</Rows>
      {children && <div className="row">{children}</div>}
    </section>
  );
}

function Place({ row, byPage }: { row: PlaceRow; byPage: boolean }) {
  const [top] = row.pages;
  return <>
    {top && !byPage ? <Out url={top}>{row.name}</Out> : <b>{row.name}</b>} <small className="muted">в {inAnswers(row.answers)}</small>
    {byPage && row.pages.length > 0 && <Rows rows={row.pages} shown={2} keyOf={(url) => url}>{(url) => <Out url={url}>{pageName(url, row.key)}</Out>}</Rows>}
  </>;
}

const Out = ({ url, children }: { url: string; children: string }) => <a href={url} target="_blank" rel="noopener noreferrer">{children}</a>;

function Rows<T>({ rows, keyOf, shown = SHOWN, children }: { rows: T[]; keyOf: (row: T) => string; shown?: number; children: (row: T) => React.ReactNode }) {
  const [all, setAll] = useState(false);
  return <>
    <ul>{(all ? rows : rows.slice(0, shown)).map((r) => <li key={keyOf(r)}>{children(r)}</li>)}</ul>
    {!all && rows.length > shown && <button type="button" className="btn ghost sm" onClick={() => setAll(true)}>Показать все: {rows.length}</button>}
  </>;
}
