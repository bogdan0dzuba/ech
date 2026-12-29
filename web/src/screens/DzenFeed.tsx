import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import type { DzenFeed as Feed } from "../api/types";
import { Banner } from "../ui/kit";
import { CopyForAi } from "./CopyForAi";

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

/** Лента полных статей с сайта клиента: что о ней видно и что делать дальше. Приняла ли ее Дзен, Echo AI не знает. */
export function DzenFeed({ onReady }: { onReady: (ready: boolean) => void }) {
  const api = useApi();
  const [feed, setFeed] = useState<Feed | null>(null);
  const [state, setState] = useState<"loading" | "failed" | "done">("loading");
  const alive = useRef(false);
  const tell = useRef(onReady);
  tell.current = onReady;
  const load = useCallback(async () => {
    setState("loading");
    tell.current(false); // прежняя готовность к новой проверке не относится
    try {
      const r = await api.getDzenFeed();
      if (!alive.current) return;
      setFeed(r);
      setState("done");
      tell.current(r.ready);
    } catch {
      if (alive.current) setState("failed");
    }
  }, [api]);
  useEffect(() => {
    alive.current = true;
    void load();
    return () => { alive.current = false; tell.current(false); };
  }, [load]);

  const again = <div className="row"><button className="btn" type="button" disabled={state === "loading"} onClick={() => void load()}>Проверить еще раз</button></div>;
  return (
    <div className="stack" data-dzen-feed>
      <h3>Полные статьи с сайта</h3>
      {state === "loading" && <p className="small muted" role="status">Смотрим ленту на сайте…</p>}
      {state === "failed" && <><Banner kind="warn">Не удалось проверить ленту. Повторите позже.</Banner>{again}</>}
      {state === "done" && feed && <>
        <p className="small muted">Дзен может сам забирать статьи целиком: с картинкой и ссылкой на сайт. Для этого на сайте нужна лента, а Дзен должен ее принять.</p>
        <Found feed={feed} pluginUrl={api.sitePluginUrl()} />
        {feed.state !== "no_site" && feed.state !== "blog_wait" && feed.state !== "cyrillic" && !feed.ready && again}
      </>}
    </div>
  );
}

function Found({ feed, pluginUrl }: { feed: Feed; pluginUrl: string }) {
  const { need } = feed;
  if (feed.state === "no_site" || !feed.feed) return <Banner kind="info">Сначала укажите сайт: Дзен берет ленту только с него.</Banner>;
  if (feed.state === "cyrillic") return <Banner kind="info">Дзен не берет ленту с сайта на кириллическом адресе. Остается перенос из Telegram.</Banner>;
  if (feed.state === "blog_wait") return <Banner kind="info">Лента появится в вашем блоге сама. Сначала закончите подключение блога.</Banner>;
  if (feed.state === "no_data") return <Banner kind="warn">Прочитать ленту на сайте не вышло, поэтому готова ли лента, неизвестно. Заявку пока не подавайте.</Banner>;
  if (feed.state !== "ok") {
    const text = feed.state === "broken" ? "Лента на сайте есть, но прочитать ее не удалось." : "Ленты на сайте пока нет.";
    if (feed.plugin) return (
      <Banner kind="info">{text} Ее отдает плагин Echo AI Connect версии 1.7.0, подключенный кнопкой «Разрешить»: обновите его, и лента появится с первой статьей. Плагин уже такой, а ленты нет: проверьте в WordPress «Настройки», «Чтение», не закрыт ли сайт от поисковых систем. <a href={pluginUrl}>Скачать плагин</a></Banner>
    );
    return feed.managed
      ? <Banner kind="info">{text} Echo AI кладет ее в блог сам в течение часа, когда вышла первая статья и блог открыт для поиска.</Banner>
      : <><Banner kind="info">{text}</Banner><CopyForAi text={task(feed.feed, need)}>Ленту один раз настраивает тот, кто ведет сайт. Скопируйте задание и отправьте ему.</CopyForAi></>;
  }
  const atRoot = ["/", "/dzen.xml"].includes(new URL(feed.feed).pathname); // WordPress в подкаталоге: главная домена не его
  const mark = (ok: boolean) => (ok ? "✓" : "○");
  return <>
    <ul className="tg-steps" style={{ listStyle: "none", paddingLeft: 0 }}>
      <li>{mark(feed.items >= need.items)} Статей в ленте: {feed.items}, нужно {need.items}</li>
      <li>{mark(feed.recent >= need.recent)} Новых за 30 дней: {feed.recent}, нужно {need.recent}</li>
      {feed.bad > 0 && <li>{mark(false)} С ошибкой: {feed.bad}, нужно 0. Нет картинки, текста, отметки noindex или ссылка ведет на другой сайт</li>}
      <li>{mark(false)} Подписчиков у канала: нужно {need.subscribers}, число смотрите в Студии Дзена</li>
    </ul>
    <p className="small">Адрес ленты: <a href={feed.feed} target="_blank" rel="noopener noreferrer">{feed.feed.replace("https://", "")}</a></p>
    {!feed.ready ? <Banner kind="warn">Заявку подавать рано. Если Дзен откажет, новую он примет только через 6 месяцев.</Banner> : <>
      <Banner kind="info">Лента готова. Перед заявкой проверьте, что у канала есть {need.subscribers} подписчиков: после отказа новую заявку Дзен примет только через 6 месяцев.</Banner>
      <ol className="tg-steps">
        <li>Откройте <a href={feed.feed} target="_blank" rel="noopener noreferrer">ленту</a> и прочитайте статьи: нет ли в них призывов купить, скидок и акций. Мы убираем их сами, но могли пропустить. Нашли: сначала напишите нам, заявку не подавайте.</li>
        <li>В Студии Дзена откройте «Свой сайт», добавьте {new URL(feed.feed).hostname} и выберите подтверждение метатегом.</li>
        <li>{feed.managed ? "Пришлите строку метатега нам и дождитесь ответа: поля для нее в кабинете пока нет."
          : feed.plugin && atRoot ? <>Вставьте строку метатега в админке сайта: «Настройки», «Echo AI Connect», «Канал в Дзене». Поля нет: <a href={pluginUrl}>обновите плагин</a>.</>
          : "Отправьте строку метатега тому, кто ведет сайт: ее ставят на главную страницу."}</li>
        <li>Подтвердите сайт, нажмите «Настроить трансляцию материалов сайта в Дзен» и вставьте адрес ленты.</li>
        <li>Когда Дзен примет ленту, отключите перенос из Telegram: у бота Дзена команда <code>/changemode</code>, ручной режим. Иначе выйдут и статья, и пост о ней. Потом уберите здесь адрес канала: развернутые посты для Дзена больше не нужны. Строка «Дзен» станет пустой, это нормально: лента работает без нее.</li>
      </ol>
    </>}
  </>;
}
