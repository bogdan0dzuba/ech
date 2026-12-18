// Смена аккаунта в браузере (docs/ACCOUNT-SWITCH.md): перед уходом из аккаунта кабинет стирает все, что помнит о нем
// во вкладке, и загружается заново. Так ни данные экранов, ни кэши, ни выбранный проект, ни черновики не попадают в
// другой аккаунт: страница с нуля читает /api/me нового человека.
import { announceAccountChange, setExpectedAccount } from "../api/account";
import { setActiveProject } from "../api/project";
import { clearBriefDrafts } from "../briefDrafts";
import { clearDiscoverCache } from "../discoverCache";
import { clearReturn } from "./returnTo";

/** Переходы страницы (подменяются в тестах). */
export const pageNav = {
  home: () => window.location.replace("/"),
  reload: () => window.location.reload(),
};

/** Забыть аккаунт вкладки и сказать другим вкладкам, что аккаунт в браузере сменился. */
export function leaveAccount(): void {
  clearReturn();
  clearDiscoverCache();
  clearBriefDrafts();
  setActiveProject(null);
  setExpectedAccount(null);
  announceAccountChange();
}

export const METHOD_LABEL: Record<string, string> = {
  yandex: "Яндекс ID",
  email: "код из письма",
  password: "пароль",
  merge: "вход после объединения",
};

export const ROLE_LABEL: Record<string, string> = { admin: "Админ", super_admin: "Суперадмин" };
