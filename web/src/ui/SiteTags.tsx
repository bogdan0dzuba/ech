import type { TestTag } from "../api/types";
import { Badge } from "./kit";

/** Слова метки «тестовый проект»: «Тест» без уточнения и два вида. */
export const TEST_TAGS: Record<"test" | TestTag, string> = { test: "Тест", training: "Тренировка", not_client: "Не клиент" };

/** Метки команды у сайта: тестовый, наш, кто ведет клиента. Одни и те же слова и цвета в списках, карточке и переключателе. */
export function SiteTags({ test, tag, internal, lead }: { test?: boolean; tag?: TestTag | null; internal?: boolean; lead?: string }) {
  if (!test && !internal && !lead) return null;
  return (
    <span className="site-tags">
      {test && <span className="badge plain site-test">{TEST_TAGS[tag ?? "test"]}</span>}
      {internal && <Badge tone="ok" plain>Наш сайт</Badge>}
      {lead && !internal && <Badge tone="accent" plain>Ведет {lead}</Badge>}
    </span>
  );
}
