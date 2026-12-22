import { Component, type ErrorInfo, type ReactNode } from "react";

interface Props {
  children: ReactNode;
  /** Место внутри кабинета: меню остается, а при смене значения (другой адрес) экран рисуется заново. */
  resetKey?: string;
}

/**
 * Ошибка при отрисовке без такой границы убирает со страницы весь кабинет: остается белый экран без слов. Граница
 * показывает, что случилось и что делать. Обычные ссылки, а не <Link>: код кабинета в этот момент мог сломаться.
 */
export class CrashGuard extends Component<Props, { error: unknown; failed: boolean }> {
  state = { error: null as unknown, failed: false };

  static getDerivedStateFromError(error: unknown) {
    return { error, failed: true };
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error("Экран кабинета не открылся", error, info.componentStack);
  }

  componentDidUpdate(prev: Props) {
    if (this.state.failed && prev.resetKey !== this.props.resetKey) this.setState({ error: null, failed: false });
  }

  render() {
    if (!this.state.failed) return this.props.children;
    const e = this.state.error;
    const code = (e instanceof Error ? `${e.name}: ${e.message}` : String(e)).slice(0, 200);
    const card = (
      <div className="state error" role="alert" data-crash>
        <h3>Экран не открылся</h3>
        <p>В кабинете случилась ошибка. Сохраненные данные и подключения на месте. Обновите страницу. Если не поможет, пришлите нам текст ошибки.</p>
        <div className="row">
          <button type="button" className="btn primary" onClick={() => window.location.reload()}>
            Обновить страницу
          </button>
          <a className="btn" href="/">
            На главную
          </a>
        </div>
        <p className="small muted" style={{ overflowWrap: "anywhere" }}>
          Текст ошибки: <span className="mono">{code}</span>
        </p>
      </div>
    );
    return this.props.resetKey === undefined ? <div className="login">{card}</div> : card;
  }
}
