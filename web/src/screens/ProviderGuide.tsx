import { useState, type ReactNode } from "react";
import type { ProviderAccess } from "../found";
import {
  CHECKED_ON,
  NO_DATA_PROVIDER_TITLE,
  PROVIDERS,
  recordsIntro,
  resolveSteps,
  SELECTEL_LEGACY_HELP,
  SELECTEL_LEGACY_WARNING,
  UNKNOWN_PROVIDER_HINT,
  UNKNOWN_PROVIDER_QUESTION,
  UNKNOWN_PROVIDER_TITLE,
  type HelpLink,
} from "../providers";
import { Banner, toast } from "../ui/kit";
import { withContact } from "../ui/contact";

/** Копирование значения по месту. Буфер недоступен: говорим прямо, значение остается на экране. */
export function CopyButton({ value, what }: { value: string; what: string }) {
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      toast("Скопировано");
    } catch {
      toast("Не удалось скопировать, выделите значение вручную");
    }
  }
  return (
    <button type="button" className="btn sm ghost copy-btn" aria-label={`Копировать ${what}`} onClick={() => void copy()}>
      Копировать
    </button>
  );
}

/** Ссылки справки: адрес виден текстом, переход только по нажатию клиентом. */
function Help({ links }: { links: HelpLink[] }) {
  if (links.length === 0) return null;
  return (
    <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
      {links.map((l) => (
        <li key={l.url} style={{ overflowWrap: "anywhere" }}>
          {l.title}:{" "}
          <a href={l.url} target="_blank" rel="noopener noreferrer">
            {l.url}
          </a>
        </li>
      ))}
    </ul>
  );
}

function Providerless({ title, children, fallback }: { title: string; children?: ReactNode; fallback?: ReactNode }) {
  return (
    <div className="stack">
      <Banner kind="info">
        <b>{title}</b>
        {children}
      </Banner>
      {fallback}
    </div>
  );
}

/**
 * Инструкция «где добавить запись» под провайдера домена (Issue #498). Шаги из данных providers.ts, значения записи клиент
 * копирует из шага 2 карточки блога. Для unknown, no_data и прочих случаев показывается запасной общий текст (fallback).
 * Пароли и ключи не просим, запись сами не создаем, серверы имен не меняем.
 * mode "full": записи уже показаны (карточка блога, шаг 2), шаги отсылают к ним. mode "preview": записей еще нет (карточка «Что мы нашли»),
 * шаги только показывают, где у провайдера добавляются записи для блога; значения кабинет покажет на шаге блога.
 */
export function ProviderGuide({ access, fallback, mode = "full", recordCount }: { access: ProviderAccess; fallback?: ReactNode; mode?: "full" | "preview"; recordCount?: number }) {
  const [variantId, setVariantId] = useState<string | null>(null);

  switch (access.kind) {
    case "platform":
      return (
        <Providerless title="Сайт открывается на адресе платформы, своего домена нет." fallback={null}>
          {" "}
          Записи у провайдера домена здесь не добавляются. Чтобы вести блог на своем адресе, нужен свой домен: подключите его на платформе или напишите нам.
        </Providerless>
      );
    case "unknown":
      return (
        <Providerless title={`${UNKNOWN_PROVIDER_TITLE}.`} fallback={fallback}>
          {" "}
          {UNKNOWN_PROVIDER_QUESTION} {UNKNOWN_PROVIDER_HINT} Если не уверены, напишите нам.
        </Providerless>
      );
    case "no_data":
      return (
        <Providerless title={`${NO_DATA_PROVIDER_TITLE}, у кого настроен ваш домен.`} fallback={fallback}>
          {" "}
          Это не значит, что настройки нет. Откройте управление доменом там, где вы им управляете: это не всегда тот, у кого домен куплен.
        </Providerless>
      );
    case "mismatch":
      return (
        <Providerless title="Не удалось сопоставить домен с адресом сайта." fallback={fallback}>
          {" "}
          Поэтому инструкцию под провайдера не показываем.
        </Providerless>
      );
    case "not_checked":
      return <>{fallback}</>;
  }

  const info = PROVIDERS[access.provider];
  if (access.legacy) {
    return (
      <div className="stack">
        <Banner kind="warn">
          <b>{SELECTEL_LEGACY_WARNING}</b> Обычную инструкцию не показываем: пока непонятно, где сейчас настроен домен.
        </Banner>
        <Help links={[SELECTEL_LEGACY_HELP]} />
        {fallback}
      </div>
    );
  }

  const variant = info.variants.length === 1 ? info.variants[0] : (info.variants.find((v) => v.id === variantId) ?? null);
  return (
    <div className="stack" data-provider={info.id}>
      <b>Как добавить запись для блога: {info.name}</b>
      <p className="small muted" style={{ margin: 0 }}>
        Пароль от кабинета провайдера нам не нужен: запись вы добавляете сами. Серверы имен домена, корень домена и почту не трогайте.
        {mode === "preview" && " Это ориентир, где у провайдера добавляются записи для блога. Нужные значения кабинет Echo AI покажет, когда вы подключите блог."}
      </p>
      {info.choice && (
        <fieldset className="pick" style={{ border: 0, padding: 0, margin: 0 }}>
          <legend className="label" style={{ marginBottom: 8 }}>
            {info.choice}
          </legend>
          {info.variants.map((v) => (
            <label key={v.id}>
              <input type="radio" name={`variant-${info.id}`} checked={variantId === v.id} onChange={() => setVariantId(v.id)} />
              <span>{v.label}</span>
            </label>
          ))}
        </fieldset>
      )}
      {variant && (
        <>
          {variant.steps.length > 0 && mode === "full" && <p className="small" style={{ margin: 0 }}><b>{recordsIntro(recordCount)}</b></p>}
          {variant.steps.length > 0 && (
            <ol className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
              {resolveSteps(variant.steps, mode, recordCount).map((s) => (
                <li key={s}>{s}</li>
              ))}
            </ol>
          )}
          {info.unconfirmed && <Banner kind="warn">Не подтверждено. {info.unconfirmed}</Banner>}
          {info.cautions.map((c) => (
            <p key={c} className="small" style={{ margin: 0 }}>
              <b>Важно:</b> {withContact(c)}
            </p>
          ))}
          <Help links={variant.help} />
          {variant.steps.length > 0 && (
            <p className="small muted" style={{ margin: 0 }}>
              Шаги составлены по справке провайдера (сверено {CHECKED_ON}), кабинет мы не открывали: названия пунктов у вас могут отличаться. Изменения доходят от нескольких минут до суток.
            </p>
          )}
        </>
      )}
    </div>
  );
}
