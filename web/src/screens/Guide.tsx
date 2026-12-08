import { Link, useParams } from "react-router-dom";
import { CONTACT_URL } from "../config";
import { EmptyState, PageHead } from "../ui/kit";

// Заглушка страницы инструкции. Тексты и их показ делает задача «инструкции подключения» (web/src/guides/*):
// она заменяет это содержимое, маршрут и идентификаторы остаются (см. src/guides.ts).
export default function Guide() {
  const { id } = useParams();
  return (
    <>
      <PageHead title="Инструкция" />
      <EmptyState
        title="Эту инструкцию мы еще готовим"
        action={
          <div className="row">
            <a className="btn" href={CONTACT_URL} target="_blank" rel="noopener noreferrer">
              Написать нам
            </a>
            <Link className="btn ghost" to="/connect">
              Назад к подключению
            </Link>
          </div>
        }
      >
        Пока вы можете написать нам, и мы подскажем шаги по вашему случаю. Код инструкции: <span className="mono">{id?.slice(0, 40)}</span>
      </EmptyState>
    </>
  );
}
