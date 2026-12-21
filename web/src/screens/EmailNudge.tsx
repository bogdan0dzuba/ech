import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import { Banner } from "../ui/kit";

/**
 * Просьба указать почту (поручение владельца 18.12, п. 1; решение 949): у человека, вошедшего через Яндекс ID без почты,
 * нет второго способа входа, и поддержке некуда ему ответить. Рассылок и отчетов на этот адрес нет: уведомления по почте
 * идут только с отдельным согласием (docs/EMAIL.md). Почта привязывается кодом из письма в «Настройках» (карточка «Способы
 * входа»): адрес попадает в аккаунт только после кода, и аккаунты по совпадению адреса не объединяются. Адрес из
 * Яндекс ID (если Яндекс его отдал) только подсказывается. В режиме поддержки просьбу не показываем: это не владелец.
 * Пока сервер не ответил, что вход по почте включен (authMethods), просьбы нет: без него кнопки «Привязать почту» нет.
 */
export function EmailNudge({ compact = false }: { compact?: boolean }) {
  const me = useMe();
  const api = useApi();
  const [emailOn, setEmailOn] = useState<boolean | null>(null);
  const needed = !me.user.email && !me.support;
  useEffect(() => {
    if (!needed) return;
    let alive = true;
    Promise.resolve()
      .then(() => api.authMethods())
      .then(
      (m) => alive && setEmailOn(m.email),
      () => alive && setEmailOn(false),
    );
    return () => {
      alive = false;
    };
  }, [api, needed]);
  if (!needed || emailOn !== true) return null;
  const hint = me.user.yandex_email ? ` Например, адрес из Яндекс ID: ${me.user.yandex_email}.` : "";
  if (compact) {
    return (
      <Banner kind="info">
        Привяжите почту: по ней можно будет войти без Яндекс ID, и поддержка сможет вам ответить. <Link to="/settings#login-methods">Указать почту</Link>
      </Banner>
    );
  }
  return (
    <Banner kind="info">
      Привяжите почту: по ней можно будет войти без Яндекс ID, и поддержка сможет вам ответить. Откройте <Link to="/settings#login-methods">«Способы входа»</Link>,
      нажмите «Привязать почту» и введите код из письма.{hint} Вход через Яндекс ID останется.
    </Banner>
  );
}
