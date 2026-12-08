import { Component, type ReactNode } from "react";

/** Catches render errors in a page so the shell (navigation, header) stays usable. Reset by changing `resetKey` (the route). */
export class ErrorBoundary extends Component<{ children: ReactNode; resetKey: string }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  componentDidCatch(error: Error) {
    console.error("[TreasuryHub] page error", error);
  }
  componentDidUpdate(prev: { resetKey: string }) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) this.setState({ error: null });
  }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="card mx-auto mt-10 max-w-xl p-6 text-center" role="alert">
        <h1>This page could not be shown</h1>
        <p className="mt-2 text-ink-muted">Something on the page failed. Your data is safe. Reload to try again, or go back to the previous page.</p>
        <div className="mt-4 flex justify-center gap-2">
          <button className="btn" onClick={() => window.history.back()}>Go back</button>
          <button className="btn btn-primary" onClick={() => window.location.reload()}>Reload</button>
        </div>
      </div>
    );
  }
}
