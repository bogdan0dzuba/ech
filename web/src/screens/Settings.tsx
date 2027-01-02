import { useEffect, useState, type ReactNode } from "react";
import { Link, Navigate, useLocation, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { beginConnect } from "../auth/login";
import { isOwner, isSeat, onlySeat, readOnly } from "../roles";
import type { DeletionStatus } from "../api/types";
import { DELETION_STATUS } from "./deletion";
import { useMe, useSession } from "../auth/session";
import { errorText, linkErrorText } from "../errors";
import { isConnectionChanged } from "../expectedSite";
import { threadsHidden } from "../threadsChannel";
import { vkHidden } from "../vkChannel";
import { GUIDE, guideUrl } from "../guides";
import { google, googleVisible } from "../google";
import { EMAIL_USER_YANDEX_HINT, needsYandexHint, yandex } from "../setup";
import { Badge, Banner, fmtDate, PageHead, toast, useAsync } from "../ui/kit";
import { withContact } from "../ui/contact";
import { CONNECTION_STATUS } from "../ui/status";
import { useAsked } from "../ui/useAsked";
import { BlogConnect, type BlogStatus } from "./BlogConnect";
import { BriefPartIfMoved } from "./BriefPart";
import { useCompanyOn } from "./companyProfile/useCompanyOn";
import { DeletionCard } from "./DeletionCard";
import { EmailNudge } from "./EmailNudge";
import { GoogleCard } from "./GoogleAccess";
import { LeadGoalsCard } from "./LeadGoals";
import { LoginMethodsCard } from "./LoginMethodsCard";
import { PackageCard } from "./PackageCard";
import { ProjectName } from "./ProjectName";
import { MySites } from "./MySites";
import { PublishingCard } from "./PublishingCard";
import { SessionsCard } from "./SessionsCard";
import { Group, Row } from "./SettingRows";
import { SiteOffCard } from "./SiteOff";
import { StartPageRow } from "./StartPage";

/** Права Яндекса простыми словами (Issue #569). Незнакомый код показываем как есть: не выдумываем, что он значит. */
const YANDEX_SCOPE: Record<string, string> = {
  "login:info": "имя и логин",
  "login:email": "почта",
  "metrika:read": "чтение Метрики",
  "metrika:write": "создание счетчика Метрики, учет чтения статей и цели для заявок в нем",
  "webmaster:hostinfo": "чтение Вебмастера",
  "webmaster:verify": "статистика Вебмастера и подтверждение прав",
};
export const scopesText = (scopes: string[]): string => (scopes.length ? scopes.map((x) => YANDEX_SCOPE[x] ?? x).join(", ") : "нет данных");

/** Личное смотрящего: адреса внутри «Настроек», которые в чужом кабинете ведут в «Мой аккаунт». */
const PERSONAL_HASH = new Set(["#profile", "#login-methods", "#sessions", "#start-page"]);

export default function Settings() {
  const me = useMe();
  // Чужой кабинет (просмотр сотрудником или поддержка): на экране только сайт клиента, личное смотрящего живет в «Моем аккаунте»
  const foreign = readOnly(me);
  const at = useLocation();
  const ya = yandex(me);
  const st = CONNECTION_STATUS[ya?.status ?? "not_connected"];
  const api = useApi();
  const { refresh, refreshQuiet } = useSession();
  const [confirm, setConfirm] = useAsked(ya?.version);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const owner = isOwner(me);
  // Кабинет ведет сотрудник (Issue #2009): клиенту только свое, чужих блоков и повторных «только владелец» нет
  const seat = isSeat(me);
  // группы свернуты: то, что требует внимания, называет сама строка
  const [deletion, setDeletion] = useState<DeletionStatus | "error" | null>(null);
  const [paused, setPaused] = useState<boolean | "error" | null>(null);
  const [blog, setBlog] = useState<BlogStatus | null>(null);
  const [pack, setPack] = useState<string | null>(null);
  const { on: company } = useCompanyOn();
  const broken = me.connections
    // «отозвано» у Google это и намеренное отключение: действия не требует (Google по желанию, решение 110)
    .filter((c) => c.provider === "yandex" ? ["action_required", "error", "revoked"].includes(c.status)
      : c.provider === "google" && googleVisible(me) && ["action_required", "error"].includes(c.status))
    .map((c) => (c.provider === "yandex" ? "Яндекс" : "Google"));
  const { hash, key } = useLocation();
  useEffect(() => {
    if (!hash) return;
    const target = document.getElementById(hash.slice(1))
      ?? Array.from(document.querySelectorAll<HTMLDetailsElement>("details[data-setting]"))
        .find((el) => el.dataset.setting === hash.slice(1));
    if (target instanceof HTMLDetailsElement) target.open = true;
    else if (target) {
      let parent = target.parentElement;
      while (parent) {
        if (parent instanceof HTMLDetailsElement) parent.open = true;
        parent = parent.parentElement;
      }
    }
    if (!target) return;
    // Оболочка после смены маршрута прокручивает страницу в начало.
    const frame = requestAnimationFrame(() => target.scrollIntoView?.({ block: "center" }));
    return () => cancelAnimationFrame(frame);
  }, [hash, key]);
  // в чужом кабинете возврат с привязки разбирает «Мой аккаунт», куда уводит переход ниже
  const notice = useLinkReturn(!foreign);
  const active = ya?.status === "connected" || ya?.status === "action_required" || ya?.status === "error";

  async function reconnect() {
    setError(null);
    try {
      await beginConnect(api);
    } catch (e) {
      setError(errorText(e));
    }
  }

  async function revoke() {
    setBusy(true);
    setError(null);
    try {
      await api.revokeYandex(ya?.version);
      await refresh();
      setConfirm(false);
      toast("Доступ отозван у нас: токены стерты");
    } catch (e) {
      setError(errorText(e));
      if (isConnectionChanged(e)) {
        setConfirm(false);
        void refreshQuiet().catch(() => undefined);
      }
    } finally {
      setBusy(false);
    }
  }

  const linked = [ya?.status === "connected" && "Яндекс", google(me)?.status === "connected" && "Google"].filter(Boolean);
  const services = broken.length > 0 ? <Badge tone="warn">Нужно действие: {broken.join(", ")}</Badge> : linked.length ? `Подключено: ${linked.join(", ")}` : "Не подключено";
  const goals = me.site?.lead_goal_ids?.length ?? 0;
  const off = me.client.site_off ?? null;

  // возврат с привязки Яндекс ID и ссылки на личные строки из чужого кабинета: все это про смотрящего
  if (foreign && (PERSONAL_HASH.has(at.hash) || new URLSearchParams(at.search).has("linked") || new URLSearchParams(at.search).has("link_error")))
    return <Navigate replace to={{ pathname: "/account", search: at.search, hash: at.hash }} />;

  // контактное лицо это сведения о клиенте, а не о смотрящем: здесь при включенном «О компании» (решение 935, раздел 6.5), иначе в анкете
  const contact = company && <Row id="contact" title="Контактное лицо"><BriefPartIfMoved section="contact" /></Row>;

  return (
    <div className="set">
      <PageHead title={foreign ? "Настройки сайта" : "Аккаунт и вход"} />
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
      {!foreign && <AccountGroup>{contact}</AccountGroup>}

      <Group title="Сайт">
        {foreign && contact}
        <Row id="project" title="Проект" value={me.client.name}>
          <dl className="settings-dl small">
            <ProjectName />
            <div><dt className="muted">Код проекта для поддержки</dt><dd style={{ margin: 0 }}><code>{me.client.slug}</code></dd></div>
          </dl>
        </Row>
        {!foreign && !onlySeat(me, me.projects ?? []) && <Row id="my-sites" title="Мои сайты"><MySites /></Row>}
        <Row id="package" title="Тариф и статьи" value={pack}><PackageCard onSummary={setPack} /></Row>
      </Group>

      <Group title="Публикации">
        <TelegramRow />
        <VkRow />
        <ThreadsRow />
        {!seat && me.site && <Row id="blog-connect" title="Подключение блога" value={blog && (blog.tone ? <Badge tone={blog.tone}>{blog.title}</Badge> : blog.title)}><BlogConnect key={me.site.url} onStatus={setBlog} /></Row>}
        {!seat && <Row id="publishing" title="Пауза публикаций" value={paused === null ? null : paused === "error" ? "Нет данных" : paused ? <Badge tone="warn">На паузе</Badge> : "Выключена"}>
          <PublishingCard onPaused={setPaused} />
        </Row>}
        {/* разрешение нам править сайт живет в «Настройках» (решение 134, раздел 3); сам экран правок у команды */}
        {me.site?.engine === "wordpress" && (
          <Row id="site-edits" title="Правки записей на сайте">
            <section className="card stack" aria-labelledby="edit-h">
              <h2 id="edit-h">Правки наших записей на сайте</h2>
              <p className="small muted">Можно разрешить нам исправлять заголовок и описание записей, которые опубликовал Echo AI. Каждую правку вы согласуете, ее можно откатить. Страницы, меню, тема и плагины не затрагиваются.</p>
              <div>
                <Link className="btn sm" to="/edit">
                  Открыть разрешение и правки
                </Link>
              </div>
            </section>
          </Row>
        )}
      </Group>

      {seat && <p className="small muted" data-testid="seat-settings">{withContact("Подключения и настройки ведет ваш менеджер Echo AI. Если нужно что-то изменить или удалить данные, напишите нам.")}</p>}

      {!seat && <Group title="Аналитика">
        <Row id="connections" title={googleVisible(me) ? "Яндекс и Google" : "Яндекс"} value={services}>
          <section className="card stack" aria-labelledby="ya-h">
            <div className="panel-title">
              <h2 id="ya-h">Яндекс ID</h2>
              <Badge tone={st.tone}>{st.label}</Badge>
            </div>
            <p className="small muted">
              Доступ: {scopesText(ya?.scopes ?? [])}. {ya?.checked_at ? `Проверен: ${fmtDate(ya.checked_at)}.` : "Дата последней проверки неизвестна."}
            </p>
            {error && <Banner kind="crit">{error}</Banner>}
            {needsYandexHint(me) && <p className="small muted">{EMAIL_USER_YANDEX_HINT}</p>}
            {!owner && <Banner kind="info">Подключение Яндекса меняет только владелец клиента.</Banner>}
            {owner && !confirm && (
              <div className="row">
                {active && (
                  <button className="btn danger" onClick={() => setConfirm(true)}>
                    Отозвать доступ
                  </button>
                )}
                {(!active || ya?.status !== "connected") && (
                  <button className="btn primary" onClick={() => void reconnect()}>
                    Подключить Метрику и Вебмастер
                  </button>
                )}
              </div>
            )}
            {confirm && (
              <Banner kind="warn">
                <b>Отозвать доступ у нас?</b> Мы сотрем сохраненные токены, данные Метрики и Вебмастера перестанут обновляться. Отзыв у самого Яндекса вы делаете в настройках Яндекс ID:{" "}
                <Link to={guideUrl(GUIDE.yandexLogin)}>как это сделать</Link>.
                <span className="row" style={{ marginTop: 10 }}>
                  <button className="btn danger sm" onClick={() => void revoke()} disabled={busy}>
                    {busy ? "Отзываем…" : "Да, отозвать"}
                  </button>
                  <button className="btn ghost sm" onClick={() => setConfirm(false)} disabled={busy}>
                    Не отзывать
                  </button>
                </span>
              </Banner>
            )}
          </section>
          <GoogleCard />
        </Row>
        <Row id="lead-goals" title="Заявки с сайта" value={goals ? `Целей: ${goals}${me.site?.lead_goals_state === "auto" ? ", выбраны автоматически" : ""}` : "Цели не выбраны"}><LeadGoalsCard /></Row>
      </Group>}

      {/* в чужом кабинете сервер это не отдает и не выполнит */}
      {!me.view_only && !seat && <Group title="Отключение и удаление">
        {(me.site || off) && (
          <Row id="site-off" title={off ? "Сайт отключен" : "Отключить сайт"} value={off ? <Badge tone="warn">Отключен {fmtDate(off.at)}</Badge> : null}><SiteOffCard /></Row>
        )}
        <Row id="danger" title="Удалить аккаунт и данные" value={deletion === "error" ? "Нет данных" : deletion ? <Badge tone={DELETION_STATUS[deletion].tone}>{DELETION_STATUS[deletion].label}</Badge> : null}>
          <DeletionCard onStatus={setDeletion} />
        </Row>
      </Group>}
    </div>
  );
}

/** Возврат с привязки Яндекс ID: ?linked=yandex или ?link_error=<код>. Читаем один раз и убираем из адреса. */
export function useLinkReturn(active: boolean): { ok: boolean; text: string } | null {
  const me = useMe();
  const { refresh } = useSession();
  const [params, setParams] = useSearchParams();
  // При отказе слияния аккаунтов подсказываем про Google, только если Google в кабинете есть.
  const googleHint = googleVisible(me);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    if (!active) return;
    const err = params.get("link_error");
    if (params.has("linked") || err) {
      const login = document.querySelector<HTMLDetailsElement>('details[data-setting="login-methods"]');
      if (login) login.open = true;
    }
    if (params.get("linked") === "yandex" && params.get("merged") === "1") {
      setNotice({
        ok: true,
        text: "Этот Яндекс ID уже был в другом вашем аккаунте, и мы объединили их: вы работаете в аккаунте с данными, пустой аккаунт удален. Если входили по почте, привяжите почту здесь заново.",
      });
      void refresh();
    } else if (params.get("linked") === "yandex") {
      setNotice({ ok: true, text: "Яндекс ID привязан к аккаунту. Теперь можно входить через него." });
      void refresh();
    } else if (err) setNotice({ ok: false, text: linkErrorText(err, { googleHint }) ?? "" });
    else return;
    const rest = new URLSearchParams(params);
    rest.delete("linked");
    rest.delete("link_error");
    rest.delete("merged");
    setParams(rest, { replace: true });
  }, [active, params, setParams, refresh, googleHint]);
  return notice;
}

/** Личное вошедшего человека: имя, входы, устройства, стартовая страница. В чужом кабинете не показывается. */
export function AccountGroup({ children }: { children?: ReactNode }) {
  const me = useMe();
  const login = [me.user.yandex_linked || me.user.yandex_login ? "Яндекс ID" : null, me.user.email].filter(Boolean).join(", ");
  return (
    <>
      <EmailNudge />
      <Group title="Аккаунт">
        <Row id="profile" title="Имя" value={me.user.display_name} />
        <Row id="login-methods" title="Способы входа" value={login}><LoginMethodsCard /></Row>
        {children}
        <Row id="sessions" title="Устройства"><SessionsCard /></Row>
        <StartPageRow />
      </Group>
    </>
  );
}

/** Сообщество ВКонтакте: состояние и переход в «Подключения», как у Telegram-канала. */
function VkRow() {
  const api = useApi();
  const me = useMe();
  const q = useAsync(() => api.getVkAccess(), [api, me.client.id]);
  if (q.status === "loading" || vkHidden(q.status === "ready" ? q.data : null)) return null;
  const value = q.status === "error" ? "Нет данных"
    : q.data.status === "active" ? q.data.group ?? "Подключено"
    : q.data.status === "needs_action" ? <Badge tone="warn">Нужно действие</Badge> : "Не подключено";
  const head = <><span className="set-name">Сообщество ВКонтакте</span><span className="set-value">{value}</span></>;
  if (!isOwner(me)) return <div className="set-row set-plain" data-setting="vk"><div className="set-head">{head}</div></div>;
  return <div className="set-row" data-setting="vk"><Link className="set-head" to="/connect#vk">{head}</Link></div>;
}

/** Профиль Threads: как сообщество ВКонтакте. */
function ThreadsRow() {
  const api = useApi();
  const me = useMe();
  const q = useAsync(() => api.getThreadsAccess(), [api, me.client.id]);
  if (q.status === "loading" || threadsHidden(q.status === "ready" ? q.data : null)) return null;
  const value = q.status === "error" ? "Нет данных"
    : q.data.status === "active" ? `@${q.data.profile ?? ""}`
    : q.data.status === "needs_action" ? <Badge tone="warn">Нужно действие</Badge> : "Не подключено";
  const head = <><span className="set-name">Профиль Threads</span><span className="set-value">{value}</span></>;
  if (!isOwner(me)) return <div className="set-row set-plain" data-setting="threads"><div className="set-head">{head}</div></div>;
  return <div className="set-row" data-setting="threads"><Link className="set-head" to="/connect#threads">{head}</Link></div>;
}

/** Канал подключается в «Подключениях»: здесь только состояние и переход. */
function TelegramRow() {
  const api = useApi();
  const me = useMe();
  const q = useAsync(() => api.getTelegramAccess(), [api, me.client.id]);
  const value = q.status === "loading" ? "" : q.status === "error" ? "Нет данных"
    : q.data.status === "active" ? q.data.channel_title ?? q.data.channel ?? "Подключен"
    : q.data.status === "needs_action" ? <Badge tone="warn">Нужно действие</Badge> : "Не подключен";
  const head = <><span className="set-name">Telegram-канал</span><span className="set-value">{value}</span></>;
  // участнику подключения недоступны (решение 101): только состояние
  if (!isOwner(me)) return <div className="set-row set-plain" data-setting="telegram"><div className="set-head">{head}</div></div>;
  return <div className="set-row" data-setting="telegram"><Link className="set-head" to="/connect#telegram">{head}</Link></div>;
}
