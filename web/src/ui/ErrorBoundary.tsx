// A screen that threw while drawing shows why and a 다시 시도 button instead of taking the whole
// page down with it (the tab may stay open for days). One per tab and one per window.
import { Component, type ErrorInfo, type ReactNode } from "react";
import { errorText } from "../api";

interface Props {
  children: ReactNode;
  /** Shown in the message: "Dashboard", "입출금 장부", ... */
  label: string;
  /** A window's boundary: the fallback is a window too, with 닫기. */
  onClose?: () => void;
}

export default class ErrorBoundary extends Component<Props, { error: unknown }> {
  state: { error: unknown } = { error: null };

  static getDerivedStateFromError(error: unknown) {
    return { error };
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error(`${this.props.label}: drawing failed`, error, info.componentStack);
  }

  render() {
    if (this.state.error === null) return this.props.children;
    const body = (
      <div className="connect-error">
        <div>{this.props.label} 화면을 그리지 못했습니다 ({errorText(this.state.error)})</div>
        <span>
          <button className="primary" onClick={() => this.setState({ error: null })}>다시 시도</button>
          {this.props.onClose && <> <button onClick={this.props.onClose}>닫기</button></>}
        </span>
      </div>
    );
    if (!this.props.onClose) return <div className="center">{body}</div>;
    return (
      <div className="modal-back">
        <div className="modal dialog" role="dialog" aria-label={this.props.label}>
          <div className="dialog-body">{body}</div>
        </div>
      </div>
    );
  }
}
