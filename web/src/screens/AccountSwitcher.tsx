import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { BrowserAccount } from "../api/types";
import { ROLE_LABEL } from "../auth/accountSwitch";
import { useSession } from "../auth/session";
import { errorText } from "../errors";
import { toast } from "../ui/kit";

const I = (d: string) => (
  <svg className="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d={d} />
  </svg>
);
const SWAP = I("M7 7h11l-3-3M17 17H6l3 3");
const ADD = I("M12 5v14M5 12h14");
const OUT_ALL = I("M15 4h4a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1h-4M10 17l-5-5 5-5M5 12h11");

/** Подпись аккаунта: имя, иначе адрес или логин с маской. Полный адрес браузер не получает (docs/ACCOUNT-SWITCH.md). */
export function accountLabel(a: BrowserAccount): string {
  return a.name ?? a.hint ?? "Аккаунт";
}

export function accountDetail(a: BrowserAccount): string {
  return [a.name ? a.hint : null, ROLE_LABEL[a.role]].filter(Boolean).join(" · ");
}

/** Пункты меню аккаунта: другие аккаунты этого браузера, «Добавить аккаунт» и «Выйти из всех аккаунтов».
 * Сменить аккаунт: сервер делает текущим сеанс другого аккаунта, кабинет загружается заново с нуля. */
export function AccountSwitchItems({ onClose, onNavigate }: { onClose: () => void; onNavigate?: () => void }) {
  const api = useApi();
  const { switchAccount, logoutBrowser } = useSession();
  const [others, setOthers] = useState<BrowserAccount[] | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let alive = true;
    Promise.resolve()
      .then(() => api.browserAccounts()) // сбой и старый сервер без маршрута: просто нет списка
      .then((list) => alive && setOthers(list.filter((a) => !a.current)))
      .catch(() => alive && setOthers([]));
    return () => {
      alive = false;
    };
  }, [api]);

  const go = async (a: BrowserAccount) => {
    if (busy) return;
    setBusy(true);
    try {
      await switchAccount(a.key);
    } catch (e) {
      setBusy(false);
      onClose();
      toast(errorText(e));
    }
  };
  const outAll = async () => {
    onClose();
    try {
      await logoutBrowser();
    } catch {
      toast("Не удалось выйти: нет связи с сервером. Повторите.");
    }
  };

  return (
    <>
      {others && others.length > 0 && (
        <div role="group" aria-label="Другие аккаунты в этом браузере" data-accounts>
          {others.map((a) => (
            <button key={a.key} type="button" role="menuitem" className="it" disabled={busy} onClick={() => void go(a)}>
              {SWAP}
              <span style={{ display: "grid", minWidth: 0 }}>
                <span style={{ overflowWrap: "anywhere" }}>Перейти: {accountLabel(a)}</span>
                {accountDetail(a) && <span className="small muted">{accountDetail(a)}</span>}
              </span>
            </button>
          ))}
        </div>
      )}
      <Link to="/login?add=1" role="menuitem" onClick={() => { onClose(); onNavigate?.(); }}>
        {ADD}
        Добавить аккаунт
      </Link>
      {others && others.length > 0 && (
        <button type="button" role="menuitem" className="it" onClick={() => void outAll()}>
          {OUT_ALL}
          Выйти из всех аккаунтов
        </button>
      )}
    </>
  );
}
