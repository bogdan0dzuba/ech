// Следующий шаг по доступам под «Что мы нашли» (Issue #1219): что сделать дальше по пробе сайта и состоянию подключений,
// и готовое сообщение разработчику сайта. Экран ничего не отправляет и не меняет: совет показан словами, текст копируется.
import { useState } from "react";
import type { Connection, Me, SiteProbe } from "../api/types";
import { google, googleGrants, googleOffers } from "../google";
import { WEBMASTER_RIGHTS, yandex } from "../setup";
import { hostOf } from "../wizard";

/** owner: клиент-владелец проекта; team: сотрудник сопровождения (роль платформы); readonly: менять подключения не может. */
export type Viewer = "owner" | "team" | "readonly";

export function viewerOf(me: Me): Viewer {
  if (me.support || me.membership_role !== "owner") return "readonly";
  return me.platform_role === "client" ? "owner" : "team";
}

const BROKEN = ["action_required", "revoked", "error"];

/** Сохраненный сайт проекта, только если проба про него же: выбор другого сайта ничего не говорит об этом. */
function siteOf(probe: SiteProbe, me?: Me) {
  return me?.site && hostOf(me.site.url) === hostOf(probe.url) ? me.site : null;
}

function brokenText(service: string, c: Connection, viewer: Viewer): string {
  const what = c.status === "revoked" ? `Доступ к ${service} отозван.` : `Доступ к ${service} перестал работать.`;
  return viewer === "team"
    ? `${what} Запросите у клиента доступы ссылкой еще раз (экран «Подключения», кнопка «Запросить доступы»). Если подключали свой аккаунт, подключите его заново там же.`
    : `${what} Подключите заново на экране «Подключения».`;
}

/**
 * Что осталось сделать по доступам. Пустой список: выбранные ресурсы подключены, действий не требуется.
 * Google и GA4 не обязательны (решения 802, 1044): без подключения Google и без ресурса GA4 шагов не появляется.
 */
export function accessSteps(probe: SiteProbe, me: Me): string[] {
  const viewer = viewerOf(me);
  const site = siteOf(probe, me);
  if (!site) {
    if (viewer === "readonly") return ["Сайт еще не сохранен в проекте: это делает владелец проекта."];
    return viewer === "team"
      ? ["Сохраните адрес сайта, затем запросите доступы у клиента ссылкой: экран «Подключения», кнопка «Запросить доступы»."]
      : ["Сохраните адрес сайта, затем подключите Яндекс на следующих шагах."];
  }
  const steps: string[] = [];
  const ya = yandex(me);
  if (ya && BROKEN.includes(ya.status)) {
    steps.push(brokenText("Яндексу", ya, viewer));
  } else if (ya?.status !== "connected") {
    steps.push(viewer === "team"
      ? "Запросите доступы у клиента ссылкой: экран «Подключения», кнопка «Запросить доступы». Клиент подтвердит их сам, регистрация в Echo AI ему не нужна."
      : "Подключите Яндекс на экране «Подключения». Если счетчик и сайт в Вебмастере на аккаунте другого человека, отправьте ему ссылку: там же кнопка «Запросить доступы».");
  } else {
    const rights = site.webmaster_rights;
    if (rights === "needs_confirm" || rights === "host_missing") steps.push(`${WEBMASTER_RIGHTS[rights].note}.`);
    if (!site.metrika_counter_id) {
      steps.push(probe.counters.status === "found" && probe.counters.ids.length > 0
        ? "На сайте стоит счетчик Метрики, но в проекте он не выбран. Выберите его на шаге «Яндекс Метрика». Если в списке его нет, он на другом аккаунте, например у прежнего подрядчика: попросите у него доступ."
        : "Выберите счетчик на шаге «Яндекс Метрика».");
    }
    if (!site.webmaster_host_id && rights !== "host_missing") steps.push("Выберите сайт на шаге «Яндекс Вебмастер».");
  }
  // Отозванный или не подключенный Google не держит блок: подключение по желанию, отключить мог сам клиент.
  const gg = google(me);
  if (me.google_available && gg && (gg.status === "action_required" || gg.status === "error")) {
    steps.push(brokenText("Google", gg, viewer));
  } else if (gg?.status === "connected" && googleOffers(me).gsc && googleGrants(gg).gsc !== false && !site.gsc_site_url) {
    steps.push("Выберите сайт Search Console на шаге «Google».");
  }
  // Только «не нашли» по коду главной: «не определили» и «нет данных» это не отсутствие счетчика.
  if (!site.metrika_counter_id && !site.ga4_property_id && probe.counters.status === "not_in_html" && probe.ga4?.status === "not_in_html") {
    steps.push("В коде главной страницы счетчики не нашли: они могут стоять через диспетчер тегов. Если после получения доступа счетчика нет и в аккаунте, его нужно создать, об этом есть сообщение разработчику ниже.");
  }
  return viewer === "readonly" && steps.length > 0 ? ["Это делает владелец проекта:", ...steps] : steps;
}

export type DeveloperCase = "analytics" | "no_counter" | "contractor" | "site_access" | "hosting" | "platform";

const CASES: Record<DeveloperCase, { label: string; request: string }> = {
  analytics: {
    label: "Нужен доступ к аналитике",
    request: "Помогите получить доступ на чтение к Яндекс Метрике и Яндекс Вебмастеру этого сайта, а если используется Google, то и к Search Console: подскажите, на чьем аккаунте они и как добавить доступ.",
  },
  no_counter: {
    label: "Не нашли ни одного счетчика",
    request: "Мы не увидели на сайте счетчик посещаемости. Проверьте, пожалуйста, стоит ли Яндекс Метрика, в том числе через диспетчер тегов. Если стоит, подскажите, на чьем он аккаунте и как получить доступ на чтение. Если не стоит, помогите создать счетчик и добавить код на сайт.",
  },
  contractor: {
    label: "Доступ у прежнего подрядчика",
    request: "Доступ к аналитике и управлению сайтом мог остаться у прежнего исполнителя. Помогите передать его владельцу сайта или назначенному им специалисту: доступ на чтение к счетчику и сайту в Вебмастере.",
  },
  site_access: {
    label: "Нет доступа к сайту",
    request: "Помогите организовать безопасный доступ к управлению сайтом для уполномоченного специалиста. Подскажите, кто может выдать нужные права.",
  },
  hosting: {
    label: "Не знаем, где расположен сайт",
    request: "Подскажите, где размещен сайт и кто управляет его доменом. Помогите найти ответственного за доступ к панели управления.",
  },
  platform: {
    label: "Неизвестна платформа",
    request: "Подскажите, на какой платформе работает сайт и кто управляет публикацией изменений. Помогите определить безопасный способ доступа.",
  },
};

/** Какое сообщение предложить первым; человек может выбрать другое. */
export function developerCase(probe: SiteProbe, me?: Me): DeveloperCase {
  const site = siteOf(probe, me);
  const chosen = Boolean(site?.metrika_counter_id || site?.ga4_property_id);
  if (!chosen && probe.counters.status === "not_in_html" && probe.ga4?.status === "not_in_html") return "no_counter";
  const yaOn = me ? yandex(me)?.status === "connected" : false;
  if (site && yaOn && !site.metrika_counter_id && probe.counters.status === "found") return "contractor";
  if (!site?.metrika_counter_id) return "analytics";
  if (probe.engine === "unknown" || !probe.engine) return "platform";
  if (probe.domain?.provider === "unknown" || probe.domain?.provider === "no_data") return "hosting";
  return "site_access";
}

export function developerMessage(host: string, kind: DeveloperCase): string {
  return `Здравствуйте! Просьба помочь по сайту ${host}. ${CASES[kind].request} Пароли и ключи передавать не нужно.`;
}

function DeveloperRequest({ probe, me }: { probe: SiteProbe; me?: Me }) {
  const [choice, setChoice] = useState<DeveloperCase | null>(null);
  const [notice, setNotice] = useState("");
  const kind = choice ?? developerCase(probe, me);
  const message = developerMessage(hostOf(probe.url), kind);
  async function copy() {
    try {
      await navigator.clipboard.writeText(message);
      setNotice("Сообщение скопировано.");
    } catch {
      setNotice("Не удалось скопировать: выделите текст и скопируйте вручную.");
    }
  }
  return (
    <details>
      <summary className="small">Сообщение разработчику сайта</summary>
      <div className="stack">
        <label className="field">
          <span className="label">Ситуация</span>
          <select className="input" value={kind} onChange={(e) => { setChoice(e.target.value as DeveloperCase); setNotice(""); }}>
            {(Object.keys(CASES) as DeveloperCase[]).map((id) => (
              <option key={id} value={id}>{CASES[id].label}</option>
            ))}
          </select>
        </label>
        <textarea className="input" rows={6} readOnly aria-label="Сообщение разработчику" value={message} onFocus={(e) => e.currentTarget.select()} />
        <div>
          <button type="button" className="btn sm" onClick={() => void copy()}>Скопировать сообщение</button>
        </div>
        {notice && <p role="status" className="small" style={{ margin: 0 }}>{notice}</p>}
        <p className="hint" style={{ margin: 0 }}>Мы его никуда не отправляем. Если разработчика нет, напишите нам.</p>
      </div>
    </details>
  );
}

/** Без сведений о вошедшем (сеанс еще не загружен) советов нет: остается только сообщение разработчику. */
export function ConnectAccessHelp({ probe, me }: { probe: SiteProbe; me?: Me }) {
  const steps = me ? accessSteps(probe, me) : [];
  const request = <DeveloperRequest probe={probe} me={me} />;
  if (me && steps.length === 0) {
    return (
      <details>
        <summary className="small">Нужна помощь с доступом?</summary>
        <div className="stack">
          <p className="small" style={{ margin: 0 }}>Выбранные ресурсы подключены, действий не требуется.</p>
          {request}
        </div>
      </details>
    );
  }
  return (
    <div className="stack">
      {steps.length > 0 && (
        <>
          <h4 style={{ margin: 0 }}>Следующий шаг</h4>
          {steps.map((s) => (
            <p key={s} style={{ margin: 0 }}>{s}</p>
          ))}
        </>
      )}
      {request}
    </div>
  );
}
