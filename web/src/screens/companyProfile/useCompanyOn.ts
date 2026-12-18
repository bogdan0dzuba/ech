// Включено ли «О компании» с автозаполнением для клиента (выключатель ECHO_COMPANY_PROFILE, решение 935): по ответу
// GET /api/company-profile, 404 feature_off значит выключено. Нужно мастеру (шаг «О компании»), «Настройкам -> Аккаунт»
// (контактное лицо) и «Подключениям» (каналы публикации): при выключенном все остается в прежней анкете.
import { useEffect, useState } from "react";
import { useApi } from "../../api/context";
import { ApiRequestError } from "../../api/types";
import { useMe } from "../../auth/session";

export interface CompanyOn {
  /** null: еще не знаем (ждем ответа). Сбой, кроме feature_off: выключено, прежний вид надежнее. То же правило у экрана
   * «О компании» (CompanyProfileScreen показывает прежнюю анкету), поэтому контакт и каналы при сбое в анкете. */
  on: boolean | null;
  /** Сведения подтверждены и после подтверждения не менялись: шаг мастера отмечен сделанным. */
  confirmed: boolean;
}

const cache = new Map<string, CompanyOn>();

export function useCompanyOn(): CompanyOn {
  const api = useApi();
  const me = useMe();
  const key = me.client.id;
  const [state, setState] = useState<CompanyOn>(() => cache.get(key) ?? { on: null, confirmed: false });
  useEffect(() => {
    let alive = true;
    setState(cache.get(key) ?? { on: null, confirmed: false });
    Promise.resolve()
      .then(() => api.getCompanyProfile())
      .then(
        (s) => {
          const v = { on: true, confirmed: s.confirmed_at !== null && !s.needs_confirm };
          cache.set(key, v);
          if (alive) setState(v);
        },
        (e) => {
          const off = e instanceof ApiRequestError && e.code === "feature_off";
          // Сбой в кэш не пишем: следующий экран спросит снова.
          const v = { on: false, confirmed: false };
          if (off) cache.set(key, v);
          if (alive) setState(v);
        },
      );
    return () => {
      alive = false;
    };
  }, [api, key]);
  return state;
}

/** Для тестов: забыть, что знали о клиентах. */
export function resetCompanyOnCache(): void {
  cache.clear();
}
