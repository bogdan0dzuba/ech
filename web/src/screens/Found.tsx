import { useState } from "react";
import type { Me } from "../api/types";
import { useSessionOptional } from "../auth/session";
import type { SiteProbe } from "../api/types";
import { foundRows, LABEL, providerAccess, type FoundRow } from "../found";
import { providerHasSteps, UNKNOWN_PROVIDER_HINT, UNKNOWN_PROVIDER_QUESTION } from "../providers";
import { Badge, fmtDate } from "../ui/kit";
import { ProviderGuide } from "./ProviderGuide";

type SupportCase = "access" | "hosting" | "contractor" | "platform" | "analytics" | "one";

const CASES: Record<SupportCase, { label: string; step: string; request: string }> = {
  access: {
    label: "Нет доступа к сайту",
    step: "Попросите владельца сайта организовать доступ для уполномоченного специалиста.",
    request: "Помогите организовать безопасный доступ к управлению сайтом для уполномоченного специалиста. Подскажите, кто может выдать нужные права.",
  },
  hosting: {
    label: "Не знаем, где расположен сайт",
    step: "Уточните у владельца, кто управляет размещением сайта и доменом.",
    request: "Подскажите, где размещен сайт и кто управляет его доменом. Помогите найти ответственного за доступ к панели управления.",
  },
  contractor: {
    label: "Сайт вел старый подрядчик",
    step: "Попросите владельца связаться с прежним подрядчиком и уточнить порядок передачи управления.",
    request: "Помогите передать управление сайтом владельцу или назначенному им специалисту. Уточните, где размещен сайт и как выдать необходимые права.",
  },
  platform: {
    label: "Неизвестна платформа",
    step: "Уточните у разработчика, на какой платформе работает сайт.",
    request: "Подскажите, на какой платформе работает сайт и кто управляет публикацией изменений. Помогите определить безопасный способ доступа.",
  },
  analytics: {
    label: "Аналитика не видна",
    step: "Проверьте подключение аккаунтов и попросите специалиста уточнить, где настроена аналитика.",
    request: "Проверьте, подключены ли к сайту Яндекс Метрика или Google Analytics, в том числе через менеджер тегов. Уточните, как получить доступ на чтение к существующим ресурсам. Если данных недостаточно, сообщите, что нужно проверить.",
  },
  one: {
    label: "Виден только один сервис",
    step: "Проверьте доступ к оставшемуся сервису, если клиент его использует.",
    request: "Помогите проверить остальные используемые сервисы аналитики и подтверждения сайта. Если они настроены, подскажите, как выдать доступ на чтение к нужному сайту. Если сервис не используется, сообщите об этом.",
  },
};

function siteHost(url: string): string | null {
  try {
    const parsed = new URL(url);
    return ["http:", "https:"].includes(parsed.protocol) && !parsed.username && !parsed.password ? parsed.hostname : null;
  } catch {
    return null;
  }
}

/** Учитываем выбранные ресурсы только для сайта текущего проекта. */
export function supportCase(probe: SiteProbe, me?: Me): SupportCase {
  const host = siteHost(probe.url);
  const site = host && me?.site && siteHost(me.site.url) === host ? me.site : null;
  if (site && me?.connections.some((c) => c.status === "revoked" || c.status === "action_required" || c.status === "error")) return "access";
  const ya = Boolean(site?.metrika_counter_id || site?.webmaster_host_id || probe.counters.status === "found" && probe.counters.ids.length);
  const google = Boolean(site?.ga4_property_id || site?.gsc_site_url || probe.ga4?.status === "found" && probe.ga4.ids.length);
  if (ya !== google) return "one";
  if (!ya && !google) return "analytics";
  if (!probe.engine || probe.engine === "unknown") return "platform";
  if (providerAccess(probe).kind === "unknown" || providerAccess(probe).kind === "no_data") return "hosting";
  return "access";
}

export function developerMessage(host: string, kind: SupportCase): string {
  return `Здравствуйте! По сайту ${host} просьба помочь. ${CASES[kind].request} Пароли и ключи передавать не нужно.`;
}

function SupportContent({ probe, me }: { probe: SiteProbe; me?: Me }) {
  const host = siteHost(probe.url);
  const [choice, setChoice] = useState<SupportCase | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [notice, setNotice] = useState("");
  if (!host) return null;
  const kind = choice ?? supportCase(probe, me);
  const message = developerMessage(host, kind);
  async function copy() {
    try {
      await navigator.clipboard.writeText(message);
      setNotice("Обращение скопировано.");
    } catch {
      setExpanded(true);
      setNotice("Скопируйте текст вручную.");
    }
  }
  return <div className="stack" key={host}>
    <h4>Следующий шаг</h4>
    <p>{CASES[kind].step}</p>
    <div><button type="button" className="btn sm" onClick={() => void copy()}>Скопировать обращение разработчику</button></div>
    {notice && <p role="status">{notice}</p>}
    <details open={expanded} onToggle={(event) => setExpanded(event.currentTarget.open)}>
      <summary className="small">Текст обращения и другие случаи</summary>
      <div className="stack">
        <label>Ситуация
          <select value={kind} onChange={(event) => { setChoice(event.target.value as SupportCase); setNotice(""); }}>
            {(Object.keys(CASES) as SupportCase[]).map((id) => <option key={id} value={id}>{CASES[id].label}</option>)}
          </select>
        </label>
        <textarea readOnly aria-label="Обращение разработчику" value={message} onFocus={(event) => event.currentTarget.select()} />
      </div>
    </details>
  </div>;
}

/** При работающих выбранных ресурсах помощь остается доступна по запросу. */
export function SupportNextStep({ probe, me }: { probe: SiteProbe; me?: Me }) {
  const site = me?.site;
  const matches = Boolean(site && siteHost(probe.url) && siteHost(probe.url) === siteHost(site.url));
  const connections = me?.connections ?? [];
  const connected = connections.filter((c) => c.status === "connected");
  const trouble = connections.some((c) => ["revoked", "action_required", "error"].includes(c.status))
    || Boolean(site?.webmaster_rights && site.webmaster_rights !== "ok");
  const bothProviders = connected.some((c) => c.provider === "yandex") && connected.some((c) => c.provider === "google");
  const ready = matches && !trouble && bothProviders && connected.every((c) =>
    c.provider === "yandex" ? Boolean(site?.metrika_counter_id && site.webmaster_host_id)
      : Boolean(site?.gsc_site_url && site.ga4_property_id));
  const content = <SupportContent probe={probe} me={me} />;
  return ready ? <details><summary className="small">Нужна помощь с доступом?</summary>{content}</details> : content;
}

/** Статус показан словом (метка) и цветом: цвет не единственный признак. */
function StatusBadge({ row }: { row: FoundRow }) {
  const tone = row.status === "found" ? "ok" : row.label === LABEL.unknown ? "warn" : undefined;
  return <Badge tone={tone}>{row.label}</Badge>;
}

/**
 * Карточка «Что мы нашли» (Issue #496, #498): простыми словами, что проба увидела на сайте и у домена. Все данные из пробы,
 * сетевых запросов экран не делает. «Не удалось проверить» и «Не проверялось» показываются отдельно от «Не нашли».
 */
export function Found({ probe }: { probe: SiteProbe }) {
  const [open, setOpen] = useState(false);
  const session = useSessionOptional();
  const me = session?.state.status === "ready" ? session.state.me : undefined;
  const rows = foundRows(probe);
  const access = providerAccess(probe);
  // Выбор шагов: у провайдера с подтвержденным путем кнопка «как добавить запись»; без шагов (RU-CENTER, REG.RU хостинг) только справка;
  // у старых серверов Selectel предупреждение уже в строке, кнопки нет.
  const canGuide = access.kind === "provider" && !access.legacy;
  const hasSteps = access.kind === "provider" && providerHasSteps(access.provider);
  const openLabel = hasSteps ? "Показать, как добавить запись у вашего провайдера" : "Показать справку провайдера";
  return (
    <section className="found" aria-labelledby="found-h">
      <div className="row-between">
        <h3 id="found-h" style={{ fontSize: 16 }}>
          Что мы нашли
        </h3>
        {probe.checked_at && <span className="small muted">Проверено {fmtDate(probe.checked_at)}</span>}
      </div>
      <ul className="found-list">
        {rows.map((r) => (
          <li key={r.id} className="found-row" data-row={r.id} data-status={r.status}>
            <span className="found-title">{r.title}</span>
            <span className="found-text">{r.text}</span>
            <StatusBadge row={r} />
            {r.warning && (
              <span className="found-warn" role="note">
                {r.warning}
              </span>
            )}
          </li>
        ))}
      </ul>
      {access.kind === "unknown" && (
        <p className="hint" style={{ margin: 0 }}>
          {UNKNOWN_PROVIDER_QUESTION} {UNKNOWN_PROVIDER_HINT} Если не уверены, напишите нам.
        </p>
      )}
      <SupportNextStep key={probe.url} probe={probe} me={me} />
      {canGuide && (
        <div className="stack">
          <div>
            <button type="button" className="btn sm found-toggle" aria-expanded={open} aria-controls="found-guide" onClick={() => setOpen((v) => !v)}>
              {open ? "Скрыть инструкцию провайдера" : openLabel}
            </button>
          </div>
          <div id="found-guide" hidden={!open}>
            {open && <ProviderGuide access={access} mode="preview" />}
          </div>
        </div>
      )}
    </section>
  );
}
