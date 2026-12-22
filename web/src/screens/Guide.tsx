import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMe } from "../auth/session";
import { CONTACT_URL } from "../config";
import { getGuide } from "../guides-data";
import { fillGuide, guideContext, substituted } from "../guides-template";
import { GUIDE, guideUrl } from "../guides";
import { Banner, EmptyState, fmtDate, PageHead } from "../ui/kit";
import { Markdown } from "../ui/Markdown";
import { hostOf } from "../wizard";

const ACCESS = new Set<string>([GUIDE.wordpress, GUIDE.tilda, GUIDE.bitrix]);

export default function Guide() {
  const { id } = useParams();
  const nav = useNavigate();
  const me = useMe();
  const [params] = useSearchParams();
  // Данные клиента: сайт из кабинета и номер счетчика из ссылки мастера (проверяется: только цифры). Номер берем, только если
  // ссылка выдана для этого же сайта: закладка прежнего проекта подставила бы новому сайту чужой счетчик.
  const here = me.site !== null && params.get("site") === hostOf(me.site.url);
  const ctx = guideContext(me.site, here ? params.get("counter") : null);
  // Страницу могли открыть по ссылке: тогда истории внутри кабинета нет, и «Назад» ведет к подключению.
  const back = () => (window.history.state?.idx > 0 ? nav(-1) : nav("/connect"));
  const g = getGuide(id);
  if (!g) {
    return (
      <>
        <PageHead title="Инструкция" />
        <EmptyState
          title="Такой инструкции нет"
          action={
            <div className="row">
              <a className="btn" href={CONTACT_URL} target="_blank" rel="noopener noreferrer">
                Написать нам
              </a>
              <button className="btn ghost" onClick={back}>
                Назад
              </button>
            </div>
          }
        >
          Возможно, ссылка устарела. Напишите нам, подскажем нужные шаги.
        </EmptyState>
      </>
    );
  }
  return (
    <>
      <PageHead title={g.title} sub={<span className="small">Проверено по справке: {g.checked ? fmtDate(g.checked) : "нет данных"}</span>}>
        <button className="btn sm" onClick={back}>
          Назад
        </button>
      </PageHead>
      {!g.verifiedLive && <Banner kind="warn">Инструкция сверена с официальной справкой, но не на живом интерфейсе. Названия кнопок в вашем кабинете могут отличаться.</Banner>}
      {substituted(ctx).length > 0 && <Banner kind="info">В текст инструкции подставлено: {substituted(ctx).join(", ")}.</Banner>}
      <section className="card">
        <Markdown source={fillGuide(g.body.replace(/^#\s.*\n+/, ""), ctx)} />
      </section>
      {ACCESS.has(g.id) && (
        <Banner kind="info">
          Что нельзя передавать, написано в <Link to={guideUrl(GUIDE.neverShare)}>отдельной инструкции</Link>.
        </Banner>
      )}
      {g.sources.length > 0 && (
        <p className="xs faint">
          Источники:{" "}
          {g.sources.map((s, i) => (
            <span key={s}>
              {i > 0 && ", "}
              <a href={s} target="_blank" rel="noopener noreferrer">
                {new URL(s).hostname}
              </a>
            </span>
          ))}
        </p>
      )}
    </>
  );
}
