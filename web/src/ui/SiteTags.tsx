import { Badge } from "./kit";

/** Метки команды у сайта: тестовый, наш, кто ведет клиента. Одни и те же слова и цвета в списках, карточке и переключателе. */
export function SiteTags({ test, internal, lead }: { test?: boolean; internal?: boolean; lead?: string }) {
  if (!test && !internal && !lead) return null;
  return (
    <span className="site-tags">
      {test && <span className="badge plain site-test">Тест</span>}
      {internal && <Badge tone="ok" plain>Наш сайт</Badge>}
      {lead && !internal && <Badge tone="accent" plain>Ведет {lead}</Badge>}
    </span>
  );
}
