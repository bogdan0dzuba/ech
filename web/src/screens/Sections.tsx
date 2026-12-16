import { NavLink, Outlet } from "react-router-dom";
import { InTabs, PageHead } from "../ui/kit";

/**
 * Разделы с вкладками (решение 134, docs/SERVICE-CABINET.md, раздел 3): «Статьи» объединяют статьи на согласовании,
 * план месяца и вышедшие; «Настройки» объединяют аккаунт, анкету о компании и уведомления. Адреса вкладок прежние,
 * старые ссылки (письма, помощь, мастер подключения) открываются как раньше.
 */
interface Tab {
  to: string;
  label: string;
}

const ARTICLE_TABS: Tab[] = [
  { to: "/articles", label: "На согласовании и в работе" },
  { to: "/strategy", label: "План месяца" },
  { to: "/published", label: "Вышли" },
];

const SETTINGS_TABS: Tab[] = [
  { to: "/settings", label: "Аккаунт" },
  { to: "/brief", label: "О компании" },
  { to: "/notifications", label: "Уведомления" },
];

function Section({ title, tabs }: { title: string; tabs: Tab[] }) {
  return (
    <div className="stack-lg">
      <PageHead title={title} />
      <nav className="tabs" aria-label={title}>
        {tabs.map((t) => (
          <NavLink key={t.to} to={t.to} end>
            {t.label}
          </NavLink>
        ))}
      </nav>
      {/* заголовок экрана вкладки остается только для чтения с экрана: крупно его рисует раздел */}
      <InTabs.Provider value={true}>
        <div className="stack">
          <Outlet />
        </div>
      </InTabs.Provider>
    </div>
  );
}

export function ArticlesSection() {
  return <Section title="Статьи" tabs={ARTICLE_TABS} />;
}

export function SettingsSection() {
  return <Section title="Настройки" tabs={SETTINGS_TABS} />;
}
