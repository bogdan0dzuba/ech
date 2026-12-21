import { useEffect, useState } from "react";
import "./Settings.css";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { beginConnect } from "../auth/login";
import { isOwner } from "../roles";
import type { DeletionStatus } from "../api/types";
import { DELETION_STATUS } from "./deletion";
import { useMe, useSession } from "../auth/session";
import { errorText, linkErrorText } from "../errors";
import { GUIDE, guideUrl } from "../guides";
import { googleVisible } from "../google";
import { EMAIL_USER_YANDEX_HINT, needsYandexHint, yandex } from "../setup";
import { Badge, Banner, fmtDate, PageHead, toast } from "../ui/kit";
import { CONNECTION_STATUS } from "../ui/status";
import { BlogConnect } from "./BlogConnect";
import { BriefPartIfMoved } from "./BriefPart";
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
import { SiteOffCard } from "./SiteOff";
import { TelegramAccess } from "./TelegramAccess";

/** Права Яндекса простыми словами (Issue #569). Незнакомый код показываем как есть: не выдумываем, что он значит. */
const YANDEX_SCOPE: Record<string, string> = {
  "login:info": "имя и логин",
  "login:email": "почта",
  "metrika:read": "чтение Метрики",
  "webmaster:hostinfo": "чтение Вебмастера",
  "webmaster:verify": "статистика Вебмастера и подтверждение прав",
};
export const scopesText = (scopes: string[]): string => (scopes.length ? scopes.map((x) => YANDEX_SCOPE[x] ?? x).join(", ") : "нет данных");

export default function Settings() {
  const me = useMe();
  const ya = yandex(me);
  const st = CONNECTION_STATUS[ya?.status ?? "not_connected"];
  const api = useApi();
  const { refresh } = useSession();
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const owner = isOwner(me);
  // группы свернуты: то, что требует внимания, называет сама строка
  const [deletion, setDeletion] = useState<DeletionStatus | null>(null);
  const broken = me.connections
    .filter((c) => (c.provider === "yandex" || (c.provider === "google" && googleVisible(me))) && ["action_required", "error", "revoked"].includes(c.status))
    .map((c) => (c.provider === "yandex" ? "Яндекс" : "Google"));
  // Возврат с привязки Яндекс ID: ?linked=yandex или ?link_error=<код>. Читаем один раз и убираем из адреса.
  const [params, setParams] = useSearchParams();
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
  // При отказе слияния аккаунтов подсказываем про Google, только если Google в кабинете есть.
  const googleHint = googleVisible(me);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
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
  }, [params, setParams, refresh, googleHint]);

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
      await api.revokeYandex();
      await refresh();
      setConfirm(false);
      toast("Доступ отозван у нас: токены стерты");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHead title="Аккаунт и вход" sub="Аккаунт, вход и разрешения." />
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
      <section className="card stack settings-account" aria-labelledby="acc-h">
        <div className="panel-title">
          <h2 id="acc-h">Аккаунт</h2>
        </div>
        <dl className="stack small" style={{ margin: 0 }}>
          <div><dt className="muted">Имя</dt><dd style={{ margin: 0 }}>{me.user.display_name}</dd></div>
          <div><dt className="muted">Логин Яндекса</dt><dd style={{ margin: 0 }}>{me.user.yandex_login ?? "не привязан"}</dd></div>
          <div><dt className="muted">Почта</dt><dd style={{ margin: 0 }}>{me.user.email ?? "не привязана"}</dd></div>
          <ProjectName />
          <div className="settings-account-code"><dt className="muted">Код проекта для поддержки</dt><dd style={{ margin: 0 }}><code>{me.client.slug}</code></dd></div>
        </dl>
      </section>
      {!me.support && <details className="card settings-detail" data-setting="my-sites"><summary>Список сайтов</summary><MySites /></details>}
      <EmailNudge />
      {/* контактное лицо: здесь при включенном «О компании» (решение 935, раздел 6.5), иначе в анкете */}
      <BriefPartIfMoved section="contact" />
      <details className="card settings-detail" data-setting="login-methods"><summary>Способы входа</summary><LoginMethodsCard /></details>
      <details className="card settings-detail" data-setting="publishing"><summary>Разрешения на публикацию</summary><PublishingCard /></details>
      <details className="card settings-detail" data-setting="telegram"><summary>Telegram-канал</summary><TelegramAccess key={`${me.client.id}:${me.membership_role}:${Boolean(me.support)}`} /></details>
      {me.site && <details className="card settings-detail" data-setting="blog-connect"><summary>Подключение блога</summary><BlogConnect /></details>}
      <details className="card settings-detail" data-setting="sessions"><summary>Активные сеансы</summary><SessionsCard /></details>
      <details className="card settings-detail" data-setting="connections"><summary><span>Связи и разрешения</span>
        {broken.length > 0 && <Badge tone="warn">Нужно действие: {broken.join(", ")}</Badge>}
      </summary>
      <section className="card stack" aria-labelledby="ya-h">
        <div className="panel-title">
          <h2 id="ya-h">Яндекс ID</h2>
          <Badge tone={st.tone}>{st.label}</Badge>
        </div>
        <p className="small muted">
          Доступ: {scopesText(ya?.scopes ?? [])}. Проверен: {fmtDate(ya?.checked_at)}.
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
      </details>
      <details className="card settings-detail" data-setting="lead-goals">
        <summary><span>Цели Метрики</span><span className="muted small">{me.site?.lead_goal_ids?.length ? `Выбрано: ${me.site.lead_goal_ids.length}` : "Выбрать цели заявок"}</span></summary>
        <LeadGoalsCard />
      </details>
      <PackageCard />
      {/* разрешение нам править сайт живет в «Настройках» (решение 134, раздел 3); сам экран правок у команды */}
      {me.site?.engine === "wordpress" && (
        <details className="card settings-detail" data-setting="site-edits"><summary>Разрешение на правки сайта</summary>
        <section className="card stack" aria-labelledby="edit-h">
          <div className="panel-title">
            <h2 id="edit-h">Правки наших записей на сайте</h2>
          </div>
          <p className="small muted">Разрешение нам исправлять заголовок и краткое описание записей, которые опубликовал Echo AI на вашем сайте WordPress. Каждую правку вы согласуете, ее можно откатить; страницы, меню, тема и плагины не затрагиваются.</p>
          <div>
            <Link className="btn sm" to="/edit">
              Открыть разрешение и правки
            </Link>
          </div>
        </section>
        </details>
      )}
      <details className="card settings-detail" data-setting="danger"><summary><span>Опасные действия</span>
        {deletion && <Badge tone={DELETION_STATUS[deletion].tone}>Удаление данных: {DELETION_STATUS[deletion].label}</Badge>}
      </summary>
        {(me.site || me.client.site_off) && <SiteOffCard />}
        <DeletionCard onStatus={setDeletion} />
      </details>
    </>
  );
}
