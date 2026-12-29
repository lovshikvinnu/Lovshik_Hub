import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { BrandMark } from "../components/BrandMark";
import { ProblemAlert } from "../components/ProblemAlert";
import { ThemeToggle } from "../components/ThemeToggle";

export function LoginPage() {
  const { status, login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const from = (location.state as { from?: string } | null)?.from ?? "/apps";

  if (status === "authenticated") {
    return <Navigate to={from} replace />;
  }

  async function handleSubmit(ev: FormEvent) {
    ev.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await login(username.trim(), password);
      navigate(from, { replace: true });
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="relative flex min-h-screen items-center justify-center bg-canvas px-4 py-12">
      <div className="fixed right-4 top-4 z-10">
        <ThemeToggle compact />
      </div>

      <div className="ui-panel w-full max-w-[360px] p-7">
        <div className="mb-6 flex items-center gap-2.5 border-b border-hairline pb-5">
          <BrandMark className="h-[18px] w-[18px] text-ink-secondary" />
          <div>
            <h1 className="text-[15px] font-semibold leading-5 tracking-[-0.015em] text-ink">
              Lovshik Hub
            </h1>
            <p className="mt-0.5 text-[11px] text-ink-muted">Administrator sign-in</p>
          </div>
        </div>

        <form onSubmit={(ev) => void handleSubmit(ev)} className="space-y-4">
          {error != null && <ProblemAlert error={error} />}

          <div>
            <label htmlFor="login-username" className="ui-label">
              Username
            </label>
            <input
              id="login-username"
              type="text"
              autoComplete="username"
              required
              value={username}
              onChange={(ev) => setUsername(ev.target.value)}
              className="ui-input"
              placeholder="admin"
            />
          </div>

          <div>
            <label htmlFor="login-password" className="ui-label">
              Password
            </label>
            <input
              id="login-password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(ev) => setPassword(ev.target.value)}
              className="ui-input"
            />
          </div>

          <button
            type="submit"
            disabled={submitting}
            className="ui-btn-primary w-full py-2 text-[13px]"
          >
            {submitting ? "Signing in…" : "Sign in"}
          </button>
        </form>

        <p className="mt-6 border-t border-hairline pt-4 text-center text-[11px] text-ink-muted">
          Private control plane · HttpOnly cookie session
        </p>
      </div>
    </div>
  );
}
