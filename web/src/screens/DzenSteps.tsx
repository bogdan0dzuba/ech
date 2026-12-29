import { useEffect, useRef, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import type { DzenAccess, DzenCheck, DzenFeed, DzenSetup, DzenSteps } from "../api/types";
import { Banner, fmtDate, plural, toast } from "../ui/kit";
import { CopyForAi } from "./CopyForAi";

export type Act = (run: () => Promise<DzenAccess>, done: string | null) => Promise<boolean>;
interface Props { setup: DzenSetup; owner: boolean; busy: boolean; act: Act }
const STUDIO = "https://dzen.ru/";
// Справка Дзена называет оба срока: полгода, а после отказа за спам или рекламу год
const AFTER = "после отказа новую Дзен примет только через полгода, а если отказал за рекламу, через год";
const out = { target: "_blank", rel: "noopener noreferrer" };

/** Где в Студии лежит метатег. Это схема, а не снимок: сам экран Дзена может отличаться. */
function StudioSketch({ site }: { site: string }) {
  return (
    <details>
      <summary>Как это выглядит в Дзене</summary>
      <figure className="dz-sketch" aria-label="Схема: Студия Дзена, Настройки, Свой сайт, Метатег">
        <div className="dz-side"><span>Публикации</span><span>Статистика</span><b>Настройки</b></div>
        <div className="dz-main">
          <b>Свой сайт</b>
          <span className="dz-field">https://{site}</span>
          <span className="dz-tabs"><span>HTML-файл</span><b>Метатег</b></span>
          <code>{'<meta name="zen-verification" content="…" />'}</code>
          <span className="small muted">Скопируйте эту строку целиком</span>
        </div>
        <figcaption className="small muted">Это схема, а не снимок: в Дзене экран может выглядеть иначе.</figcaption>
      </figure>
    </details>
  );
}

const manualTask = (tag: string, site: string) => `Добавьте на главную страницу https://${site}/ внутрь <head> строку:

${tag}

Это подтверждение сайта для Дзена. На других страницах строка не нужна, на вид сайта она не влияет. Если на сайте есть кеш, очистите его.
Проверка: откройте исходный код главной страницы и найдите zen-verification.`;

/** Шаг 2: клиент вставляет метатег, на сайт его ставит Echo AI, где есть доступ, и проверяет главную. */
export function DzenTag({ setup, owner, busy, act, check }: Props & { check: DzenCheck | null }) {
  const api = useApi();
  const [tag, setTag] = useState("");
  const [edit, setEdit] = useState(false);
  const site = setup.site!;
  const verify = () => act(() => api.checkDzenTag(), null);
  // Метатег сохранили раньше, а на сайте его еще не видели: проверяем сами, когда клиент вернулся
  const asked = useRef(false);
  const pending = owner && !!setup.tag && !setup.tag_seen_at;
  useEffect(() => {
    if (asked.current || !pending || check) return;
    asked.current = true;
    void verify();
  }); // act и api меняются на каждом выводе, повтор держит asked

  const save = async (e: FormEvent) => {
    e.preventDefault();
    asked.current = true;
    if (await act(() => api.saveDzenTag(tag.trim(), setup.site), null)) setEdit(false);
  };
  // Наша проверка не обязательна: сайт бывает закрыт от роботов или подтвержден раньше, а знает это только клиент
  const already = <button className="btn ghost" type="button" disabled={busy} onClick={() => void act(() => api.saveDzenSteps({ site_confirmed: true, site: setup.site }), null)}>Дзен уже подтвердил сайт</button>;
  if (setup.site_confirmed) return (
    <p className="small">✓ Дзен подтвердил сайт {site}. {owner && <button className="btn ghost" type="button" disabled={busy} onClick={() => void act(() => api.saveDzenSteps({ site_confirmed: false, site: setup.site }), null)}>Подтвердить заново</button>}</p>
  );
  if (!owner) return <p className="small muted">Сайт подтверждает владелец проекта.</p>;
  if (!setup.tag || edit) return (
    <form className="stack" onSubmit={(e) => void save(e)}>
      <ol className="tg-steps">
        <li>Откройте <a href={STUDIO} {...out}>Дзен</a>, зайдите в Студию, «Настройки», «Свой сайт».</li>
        <li>Добавьте сайт <b>{site}</b> и выберите «Метатег».</li>
        <li>Скопируйте строку целиком и вставьте сюда. {setup.via === "manual" ? "Мы подготовим задание тому, кто ведет сайт, и проверим результат." : setup.via === "plugin" ? "На сайт мы поставим ее сами, через плагин Echo AI Connect 1.7.0." : "На сайт мы поставим ее сами."}</li>
      </ol>
      <StudioSketch site={site} />
      <label htmlFor="dzen-tag">Строка метатега</label>
      <input id="dzen-tag" className="input mono" type="text" autoComplete="off" spellCheck={false} maxLength={1000} placeholder='<meta name="zen-verification" content="…" />' value={tag} disabled={busy} onChange={(e) => setTag(e.target.value)} />
      <div className="row"><button className="btn primary" type="submit" disabled={busy || !tag.trim()}>{busy ? "Проверяем сайт…" : setup.via === "manual" ? "Сохранить метатег" : "Поставить на сайт"}</button>{edit ? <button className="btn ghost" type="button" disabled={busy} onClick={() => setEdit(false)}>Отмена</button> : already}</div>
    </form>
  );
  const seen = setup.tag_seen_at !== null;
  return (
    <div className="stack">
      {busy && !check && !seen ? <p className="small muted" role="status">Проверяем сайт…</p> : <TagState setup={setup} check={check} />}
      {seen && <p className="small">Вернитесь в Студию Дзена и нажмите там «Проверить». У сайта появится зеленая галочка: отметьте это здесь.</p>}
      {!seen && setup.via === "manual" && <CopyForAi text={manualTask(setup.tag, site)}>Отправьте задание тому, кто ведет сайт. Когда строка появится, мы увидим ее сами.</CopyForAi>}
      <div className="row">
        {seen && <button className="btn primary" type="button" disabled={busy} onClick={() => void act(() => api.saveDzenSteps({ site_confirmed: true, site: setup.site }), null)}>Дзен подтвердил сайт</button>}
        <button className="btn" type="button" disabled={busy} onClick={() => void verify()}>Проверить сайт</button>
        <button className="btn ghost" type="button" disabled={busy} onClick={() => { setTag(""); setEdit(true); }}>Вставить другую строку</button>
        {!seen && already}
      </div>
    </div>
  );
}

function TagState({ setup, check }: { setup: DzenSetup; check: DzenCheck | null }) {
  const api = useApi();
  if (setup.tag_seen_at) return <Banner kind="info">✓ Метатег стоит на главной странице {setup.site}.</Banner>;
  if (check?.problem === "no_plugin") return <Banner kind="warn">Метатег сохранен. Чтобы мы поставили его на сайт, обновите плагин Echo AI Connect до версии 1.7.0 и нажмите «Проверить сайт». <a href={api.sitePluginUrl()}>Скачать плагин</a></Banner>;
  if (check?.problem === "forbidden") return <Banner kind="warn">Метатег сохранен, но WordPress не дал нам записать его. Вставьте строку сами: в админке сайта «Настройки», «Echo AI Connect», «Канал в Дзене».</Banner>;
  if (check?.problem === "no_access") return <Banner kind="warn">Метатег сохранен, но доступа к WordPress у нас сейчас нет. Подключите сайт заново в строке «Подключение блога» и нажмите «Проверить сайт». Или вставьте строку сами: в админке сайта «Настройки», «Echo AI Connect», «Канал в Дзене».</Banner>;
  if (check?.problem === "busy" || check?.problem === "paused") return <Banner kind="warn">Метатег сохранен, но поставить его сейчас не вышло: {check.problem === "busy" ? "идет другая проверка" : "запись на сайты временно остановлена"}. Нажмите «Проверить сайт» позже.</Banner>;
  if (check?.problem) return <Banner kind="warn">Метатег сохранен, но сайт не ответил. Нажмите «Проверить сайт» через несколько минут.</Banner>;
  if (setup.via === "blog") return <Banner kind="info">Метатег сохранен. На сайте он появится в течение часа, а если в блоге еще нет статей, то вместе с первой. Вернитесь и нажмите «Проверить сайт». В Дзене пока ничего не нажимайте.</Banner>;
  if (check?.found === "no_data") return <Banner kind="warn">Метатег сохранен. Прочитать главную страницу сайта не вышло, проверьте позже.</Banner>;
  if (setup.via === "plugin" && check) return <Banner kind="warn">Метатег записан на сайт, но на главной его пока не видно. Очистите кеш сайта и нажмите «Проверить сайт».</Banner>;
  if (!check) return <Banner kind="info">Метатег сохранен. Нажмите «Проверить сайт».</Banner>;
  return <Banner kind="info">Метатег сохранен. На сайте его пока нет.</Banner>;
}

/** Чего не хватает до заявки, словами. Пусто: все готово. */
export function missing(setup: DzenSetup, feed: DzenFeed): string[] {
  const { need } = feed, left: string[] = [];
  if (!setup.site_confirmed) left.push("подтвердить сайт в Дзене");
  if (feed.state !== "ok") left.push("дождаться ленты на сайте");
  else {
    const items = need.items - feed.items, recent = need.recent - feed.recent, more = Math.max(items, recent);
    if (more > 0) left.push(`выпустить еще ${plural(more, "статью", "статьи", "статей")}`);
    if (feed.bad > 0) left.push("исправить ошибки ленты");
  }
  const people = setup.subscribers === null ? null : need.subscribers - setup.subscribers;
  if (people === null) left.push("указать число подписчиков");
  else if (people > 0) left.push(`набрать ${plural(people, "подписчика", "подписчика", "подписчиков")}`);
  return left;
}

const of = (have: number, need: number) => (have > need ? `${have}, нужно от ${need}` : `${have} из ${need}`);

/** Шаг 3: условия Дзена одной таблицей. */
export function DzenReadiness({ setup, feed, owner, busy, act, telegram, keeps }: Props & { feed: DzenFeed; telegram: boolean; keeps: boolean }) {
  const api = useApi();
  const { need } = feed, ok = feed.state === "ok";
  const [people, setPeople] = useState(setup.subscribers === null ? "" : String(setup.subscribers));
  const mark = (done: boolean) => (done ? "✓" : "○");
  const left = missing(setup, feed);
  const save = (e: FormEvent) => {
    e.preventDefault();
    if (/^\d{1,8}$/.test(people.trim())) void act(() => api.saveDzenSteps({ subscribers: Number(people), site: setup.site }), "Сохранено.");
  };
  return <>
    <ul className="tg-steps dz-ready">
      <li>{mark(setup.site_confirmed)} Сайт подтвержден в Дзене</li>
      <li>{mark(ok)} Лента на сайте{ok && <>: <a href={feed.feed!} {...out}>открыть</a></>}</li>
      <li>{mark(ok && feed.items >= need.items)} Статей в ленте: {of(feed.items, need.items)}</li>
      <li>{mark(ok && feed.recent >= need.recent)} Новых статей за 30 дней: {of(feed.recent, need.recent)}</li>
      {feed.bad > 0 && <li>{mark(false)} С ошибкой: {feed.bad}. Нет картинки, текста, отметки noindex или ссылка ведет на другой сайт</li>}
      <li>{mark((setup.subscribers ?? 0) >= need.subscribers)} Подписчиков у канала: {setup.subscribers === null ? "не указано" : of(setup.subscribers, need.subscribers)}
        {owner && <form className="row" onSubmit={save}>
          <input className="input dz-people" type="text" inputMode="numeric" maxLength={8} aria-label="Подписчиков у канала сейчас" placeholder="Сколько сейчас" value={people} disabled={busy} onChange={(e) => setPeople(e.target.value)} />
          <button className="btn" type="submit" disabled={busy || !/^\d{1,8}$/.test(people.trim()) || Number(people) === setup.subscribers}>Сохранить</button>
        </form>}
      </li>
    </ul>
    {setup.status === null && left.length > 0 && <Banner kind="warn">{telegram && "Пока Дзен не принял ленту, в канал идут посты из Telegram, если вы включили перенос ниже. "}До полных статей осталось: {left.join(", ")}. {keeps && "Ленту мы обновляем сами. "}Заявку пока не подавайте: {AFTER}.</Banner>}
  </>;
}

/** Два пути сразу дают дубль: и статью лентой, и анонс о ней из Telegram. */
const StopSync = () => <>Отключить перенос: у <a href="https://t.me/zen_sync_bot" {...out}>бота Дзена</a> команда <code>/changemode</code>, ручной режим. Иначе выйдут и статья, и анонс о ней.</>;

/** Шаг 4: заявка. Отправляет ее клиент в Студии, ответ Дзена он отмечает здесь: сами мы его не видим. */
export function DzenApply({ setup, feed, owner, busy, act, telegram }: Props & { feed: DzenFeed | null; telegram: boolean }) {
  const api = useApi();
  const [mistake, setMistake] = useState(false);
  const to = (status: NonNullable<DzenSteps["status"]>) => () => void act(() => api.saveDzenSteps({ status, site: setup.site }), null);
  const button = (text: string, status: NonNullable<DzenSteps["status"]>, kind = "") => owner && <button className={`btn ${kind}`} type="button" disabled={busy} onClick={to(status)}>{text}</button>;
  if (setup.status === "accepted") return <>
    <Banner kind="info">✓ Дзен принял ленту. Новые статьи он берет с сайта сам.</Banner>
    {telegram && <p className="small"><StopSync /> Дзен мог загрузить и статьи, о которых уже были анонсы: лишние анонсы удалите в Студии, если они мешают.</p>}
    <div className="row">{button("Лента больше не работает", "none", "ghost")}</div>
  </>;
  if (setup.status === "sent") return <>
    <Banner kind="info">Лента на проверке у Дзена, отмечено {fmtDate(setup.status_at)}. Ответ придет в Студию, отметьте его здесь.</Banner>
    {telegram && <p className="small">До ответа перенос из Telegram не трогайте. Дзен принял ленту: сразу отключите перенос и нажмите «Дзен принял ленту». <StopSync /></p>}
    <div className="row">{button("Дзен принял ленту", "accepted", "primary")}{button("Дзен отказал", "rejected")}{button("Заявку не отправляли", "none", "ghost")}</div>
  </>;
  if (setup.status === "rejected") {
    const again = new Date(setup.status_at ?? Date.now());
    again.setMonth(again.getMonth() + 6);
    return <>
      <Banner kind="warn">Дзен отказал {fmtDate(setup.status_at)}. Причину смотрите в Студии. Новую заявку он примет не раньше {fmtDate(again.toISOString())}, а если отказал за рекламу, через год. До этого в Дзен можно переносить посты из Telegram.</Banner>
      <div className="row">{Date.now() >= again.getTime() ? button("Подать заявку снова", "none", "ghost")
        : mistake ? <>{button("Да, отказа не было", "sent")}<button className="btn ghost" type="button" onClick={() => setMistake(false)}>Отмена</button></>
        : owner && <button className="btn ghost" type="button" disabled={busy} onClick={() => setMistake(true)}>Отметили по ошибке</button>}</div>
    </>;
  }
  if (!feed?.feed) return null; // подавать нечего, пока ленту не прочитали
  const url = feed.feed;
  async function copy() {
    try {
      await navigator.clipboard.writeText(url);
      toast("Адрес ленты скопирован");
    } catch {
      toast("Не удалось скопировать: выделите адрес вручную");
    }
  }
  return <>
    <Banner kind="info">Все готово к заявке. Ее подаете вы: войти в ваш Дзен мы не можем.</Banner>
    <ol className="tg-steps">
      <li>Откройте <a href={url} {...out}>ленту</a> и прочитайте статьи: нет ли в них призывов купить, скидок и акций. Мы убираем их сами, но могли пропустить. Нашли: сначала напишите нам, заявку не подавайте.</li>
      <li>Проверьте в Студии, что подписчиков не меньше {feed.need.subscribers}: {AFTER}.</li>
      <li>В Студии, «Настройки», «Свой сайт», нажмите «Транслировать материалы в Дзен» и вставьте адрес ленты: <span className="mono small">{url}</span> <button className="btn" type="button" onClick={() => void copy()}>Скопировать адрес</button></li>
      <li>Отправьте ленту на проверку и отметьте это здесь.</li>
    </ol>
    <div className="row">{button("Лента отправлена на проверку", "sent", "primary")}</div>
  </>;
}
