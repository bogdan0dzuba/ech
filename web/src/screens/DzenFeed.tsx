import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import type { DzenCheck, DzenFeed as Feed, DzenRepo as Repo, DzenSetup } from "../api/types";
import { Banner, plural } from "../ui/kit";
import { CopyForAi } from "./CopyForAi";
import { DzenRepo } from "./DzenRepo";
import { DzenApply, DzenReadiness, DzenTag, missing, type Act } from "./DzenSteps";

const task = (feed: string, need: Feed["need"]) => `Сделайте на сайте ленту статей для Дзена (RSS 2.0) по адресу ${feed}. Адрес открыт без входа и не закрыт в robots.txt.

В ленте последние 50 статей раздела, где выходят наши статьи, новые сверху. Лента обновляется сама, когда выходит статья. Для первой заявки Дзену нужно не меньше ${need.items} статей.

У каждой статьи (item):
- title: заголовок;
- link и guid: полный адрес статьи на этом сайте, без меток utm;
- pubDate: дата выхода в формате RFC 822;
- category: format-article, и вторая category: noindex (копию в Дзене поиск не показывает);
- enclosure с url и type: картинка статьи шириной от 700 пикселей;
- content:encoded в CDATA: полный текст статьи, первой картинка в figure. Разрешены только теги p, a, b, i, u, s, h1-h4, blockquote, ul, ol, li, img, figure, figcaption. Таблицы замените списками, скрипты, формы и кнопки уберите.

У корневого тега rss нужно xmlns:content="http://purl.org/rss/1.0/modules/content/".
Проверка: лента открывается в браузере без ошибок, у каждой статьи есть полный текст и картинка.`;

/** Шаги 2-4: подтверждение сайта, готовность ленты и заявка. Подтвердил ли сайт и принял ли ленту Дзен, говорит клиент. */
export function DzenFeed({ setup, repo, refresh, check, owner, busy, act, telegram, onReady }: {
  setup: DzenSetup; repo: Repo | null; refresh: () => void; check: DzenCheck | null; owner: boolean; busy: boolean; act: Act; telegram: boolean; onReady: (ready: boolean) => void;
}) {
  const api = useApi();
  const [feed, setFeed] = useState<Feed | null>(null);
  const [state, setState] = useState<"loading" | "failed" | "done">("loading");
  const alive = useRef(false);
  const load = useCallback(async () => {
    setState("loading");
    try {
      const r = await api.getDzenFeed();
      if (!alive.current) return;
      setFeed(r);
      setState("done");
    } catch {
      if (alive.current) setState("failed");
    }
  }, [api]);
  useEffect(() => {
    alive.current = true;
    void load();
    return () => { alive.current = false; };
  }, [load]);

  const shown = state === "done" ? feed : null;
  const blocked = shown !== null && ["no_site", "cyrillic", "blog_wait"].includes(shown.state);
  // ответ Дзена клиент отмечает, даже если ленту сейчас прочитать не вышло
  const apply = !blocked && (setup.status !== null || shown !== null && missing(setup, shown).length === 0);
  const ready = apply && setup.status !== "rejected"; // до заявки и после отказа статьи идут через Telegram
  const tell = useRef(onReady);
  tell.current = onReady;
  useEffect(() => {
    tell.current(ready);
    return () => tell.current(false);
  }, [ready]);

  // своя лента сайта сломана: поверх нее нашу не предлагаем, чинит тот, кто ведет сайт
  const ours = blocked || !setup.site || repo?.state === "offer" && shown?.state === "broken" ? null : repo;
  const steps = { setup, owner, busy, act };
  return (
    <div className="stack" data-dzen-feed>
      <p className="small muted">Дзен может сам забирать статьи с сайта целиком: с картинкой и ссылкой на сайт. Подключить это нужно один раз.</p>
      {setup.site && !blocked && <><h3>Шаг 2. Подтвердите сайт</h3><DzenTag {...steps} check={check} /></>}
      <h3>{blocked ? "Полные статьи с сайта" : setup.status === "accepted" ? "Лента на сайте" : "Шаг 3. Готовность к заявке"}</h3>
      {state === "loading" && <p className="small muted" role="status">Смотрим ленту на сайте…</p>}
      {state === "failed" && <Banner kind="warn">Не удалось проверить ленту. Повторите позже.</Banner>}
      {shown && <Problem feed={shown} sent={setup.status !== null} pluginUrl={api.sitePluginUrl()} repo={ours} />}
      {shown && ours && <DzenRepo repo={ours} site={setup.site!} live={shown.state === "ok"} owner={owner} busy={busy} act={act}><Task feed={shown} /></DzenRepo>}
      {shown && !blocked && setup.status !== "accepted" && <DzenReadiness key={setup.subscribers} {...steps} keeps={shown.managed || shown.plugin || !!ours && !["offer", "off", "stopped"].includes(ours.state)} feed={shown} telegram={telegram} />}
      {shown?.state === "ok" && setup.status === "accepted" && <p className="small">В ленте {plural(shown.items, "статья", "статьи", "статей")}, {shown.bad > 0 ? `с ошибкой ${shown.bad}` : "ошибок нет"}. <a href={shown.feed!} target="_blank" rel="noopener noreferrer">Открыть ленту</a></p>}
      {state !== "loading" && !blocked && <div className="row"><button className="btn" type="button" onClick={() => { void load(); refresh(); }}>Проверить ленту еще раз</button></div>}
      {apply && <><h3>Шаг 4. Заявка в Дзен</h3><DzenApply {...steps} feed={shown} telegram={telegram} /></>}
    </div>
  );
}

/** Почему ленты нет и кто ее поставит. Лента читается: ничего. */
function Problem({ feed, sent, pluginUrl, repo }: { feed: Feed; sent: boolean; pluginUrl: string; repo: Repo | null }) {
  if (feed.state === "no_site" || !feed.feed) return <Banner kind="info">Сначала укажите сайт: Дзен берет ленту только с него.</Banner>;
  if (feed.state === "cyrillic") return <Banner kind="info">Дзен не берет ленту с сайта на кириллическом адресе. Остается перенос из Telegram.</Banner>;
  if (feed.state === "blog_wait") return <Banner kind="info">Лента появится в вашем блоге сама. Сначала закончите подключение блога.</Banner>;
  if (feed.state === "no_data") return <Banner kind="warn">Прочитать ленту на сайте не вышло, поэтому готова ли лента, неизвестно. {sent ? "Повторите позже." : "Заявку пока не подавайте."}</Banner>;
  if (feed.state === "ok") return null;
  const text = feed.state === "broken" ? "Лента на сайте есть, но прочитать ее не удалось." : "Ленты на сайте пока нет.";
  if (feed.plugin) return (
    <Banner kind="info">{text} Ее отдает плагин Echo AI Connect версии 1.7.0 или новее, подключенный кнопкой «Разрешить»: обновите его, и лента появится с первой статьей. Плагин уже такой, а ленты нет: проверьте в WordPress «Настройки», «Чтение», не закрыт ли сайт от поисковых систем. <a href={pluginUrl}>Скачать плагин</a></Banner>
  );
  if (repo) return repo.state === "offer" ? <Banner kind="info">{text}</Banner> : null; // что с файлом, говорит DzenRepo
  return feed.managed
    ? <Banner kind="info">{text} Echo AI кладет ее в блог сам в течение часа, когда вышла первая статья и блог открыт для поиска.</Banner>
    : <><Banner kind="info">{text}</Banner><Task feed={feed} /></>;
}

function Task({ feed }: { feed: Feed }) {
  return <CopyForAi text={task(feed.feed ?? "", feed.need)}>Ленту один раз настраивает тот, кто ведет сайт. Скопируйте задание и отправьте ему.</CopyForAi>;
}
