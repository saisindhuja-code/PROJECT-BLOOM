import { useCallback, useEffect, useRef, useState } from "react";
import { FlowerPreview } from "../components/FlowerPreview";
import { api, errorMessage } from "../lib/api";
import { neonEmailAuth } from "../lib/neonAuth";
import { Link, useRouter } from "../lib/router";
import { useSession } from "../lib/session";
import { localStore } from "../lib/store";

interface GoogleCredentialResponse {
  credential?: string;
}

interface GoogleIdentityApi {
  initialize(options: { client_id: string; callback: (response: GoogleCredentialResponse) => void }): void;
  renderButton(
    parent: HTMLElement,
    options: { theme: "outline"; size: "large"; text: "continue_with"; shape: "rectangular"; width: string },
  ): void;
}

declare global {
  interface Window {
    google?: { accounts: { id: GoogleIdentityApi } };
  }
}

const GOOGLE_IDENTITY_SCRIPT = "https://accounts.google.com/gsi/client";
let googleScriptLoad: Promise<void> | null = null;

function loadGoogleIdentity(): Promise<void> {
  if (window.google?.accounts.id) return Promise.resolve();
  if (!googleScriptLoad) {
    googleScriptLoad = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = GOOGLE_IDENTITY_SCRIPT;
      script.async = true;
      script.defer = true;
      script.onload = () => resolve();
      script.onerror = () => {
        googleScriptLoad = null;
        reject(new Error("Google sign-in couldn't load."));
      };
      document.head.appendChild(script);
    });
  }
  return googleScriptLoad;
}

function GoogleSignInButton({
  clientId,
  onCredential,
}: {
  clientId: string;
  onCredential: (credential: string) => void;
}) {
  const buttonRef = useRef<HTMLDivElement>(null);
  const [loadError, setLoadError] = useState("");

  useEffect(() => {
    let cancelled = false;
    void loadGoogleIdentity()
      .then(() => {
        if (cancelled || !buttonRef.current || !window.google) return;
        window.google.accounts.id.initialize({
          client_id: clientId,
          callback: (response) => {
            if (response.credential) onCredential(response.credential);
            else setLoadError("Google didn't return a sign-in credential.");
          },
        });
        buttonRef.current.replaceChildren();
        window.google.accounts.id.renderButton(buttonRef.current, {
          theme: "outline",
          size: "large",
          text: "continue_with",
          shape: "rectangular",
          width: "320",
        });
      })
      .catch((error: unknown) => {
        if (!cancelled) setLoadError(errorMessage(error));
      });
    return () => {
      cancelled = true;
    };
  }, [clientId, onCredential]);

  return (
    <div className="stack tight">
      <div ref={buttonRef} />
      {loadError && <p className="form-error" role="alert">{loadError}</p>}
    </div>
  );
}

interface AuthConfig {
  google_client_id: string | null;
  neon_auth_url: string | null;
}

type AuthMethod = "email" | "username";

export function AuthPage({ mode }: { mode: "signin" | "signup" }) {
  const { signIn, signUp, signInWithGoogle, signInWithNeon, recipe, serverOnline, useThisDevice } = useSession();
  const { navigate, query } = useRouter();
  const [username, setUsername] = useState("");
  const [email, setEmail] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // undefined while loading; null if the server couldn't be asked.
  const [config, setConfig] = useState<AuthConfig | null | undefined>(undefined);
  const [chosenMethod, setChosenMethod] = useState<AuthMethod | null>(null);

  useEffect(() => {
    let cancelled = false;
    api<AuthConfig>("/api/auth/config")
      .then((value) => {
        if (!cancelled) setConfig(value);
      })
      .catch(() => {
        if (!cancelled) setConfig(null);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const neonAuthUrl = config?.neon_auth_url ?? null;
  const googleClientId = config?.google_client_id ?? null;
  // Email (Neon Auth) is the default whenever it is configured; Bloom usernames stay available.
  const method: AuthMethod = chosenMethod ?? (neonAuthUrl ? "email" : "username");

  const chooseMethod = (next: AuthMethod) => {
    setChosenMethod(next);
    setError("");
    setPassword("");
    setConfirm("");
  };

  const finishSignIn = useCallback(async () => {
    const counts = await localStore.counts().catch(() => ({ entries: 0, designs: 0, albums: 0 }));
    const next = query.get("next");
    navigate(
      counts.entries + counts.designs > 0 ? "/account?move=1" : next && next.startsWith("/") ? next : "/journal",
      { replace: true },
    );
  }, [navigate, query]);

  const handleGoogleCredential = useCallback(
    async (credential: string) => {
      setError("");
      setBusy(true);
      try {
        await signInWithGoogle(credential);
        await finishSignIn();
      } catch (e) {
        setError(errorMessage(e));
        setBusy(false);
      }
    },
    [finishSignIn, signInWithGoogle],
  );

  const submit = async () => {
    setError("");
    if (mode === "signup" && password !== confirm) {
      setError("The two passwords don't match.");
      return;
    }
    setBusy(true);
    try {
      if (method === "email") {
        if (!neonAuthUrl) throw new Error("Email sign-in isn't available right now.");
        const token = await neonEmailAuth(neonAuthUrl, mode, { email: email.trim(), password, name: displayName });
        await signInWithNeon(token);
      } else if (mode === "signin") {
        await signIn(username, password);
      } else {
        await signUp(username, displayName || username, password);
      }
      await finishSignIn();
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };

  return (
    <main className="page">
      <div className="auth stack">
        <div style={{ width: 180 }}>
          <FlowerPreview recipe={{ ...recipe, showHearts: false }} framing="tight" background={false} />
        </div>
        <div>
          <p className="eyebrow">{mode === "signin" ? "Welcome back" : "Start your journal"}</p>
          <h1>{mode === "signin" ? "Sign in" : "Create an account"}</h1>
        </div>
        {!serverOnline && (
          <p className="notice error">
            The Bloom server can't be reached, so accounts are unavailable right now. You can keep using Bloom on this
            device and move everything into an account later.
          </p>
        )}
        {config === undefined && serverOnline ? (
          <p className="muted small">
            <span className="spinner" /> Loading sign-in…
          </p>
        ) : (
          <>
            {neonAuthUrl && (
              <div className="segmented" role="group" aria-label="Sign-in method">
                <button type="button" aria-pressed={method === "email"} onClick={() => chooseMethod("email")}>
                  Email
                </button>
                <button type="button" aria-pressed={method === "username"} onClick={() => chooseMethod("username")}>
                  Bloom username
                </button>
              </div>
            )}
            <form
              className="stack"
              onSubmit={(e) => {
                e.preventDefault();
                void submit();
              }}
            >
              {mode === "signup" && (
                <label className="field">
                  <span>Your name (shown to friends)</span>
                  <input
                    type="text"
                    autoComplete="nickname"
                    maxLength={48}
                    value={displayName}
                    onChange={(e) => setDisplayName(e.target.value)}
                  />
                </label>
              )}
              {method === "email" ? (
                <label className="field">
                  <span>Email</span>
                  <input
                    type="email"
                    autoComplete="email"
                    required
                    maxLength={254}
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                  />
                </label>
              ) : (
                <label className="field">
                  <span>Username</span>
                  <input
                    type="text"
                    autoComplete="username"
                    required
                    minLength={3}
                    maxLength={32}
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                  />
                </label>
              )}
              <label className="field">
                <span>Password {mode === "signup" && "(8+ characters)"}</span>
                <input
                  type="password"
                  autoComplete={mode === "signin" ? "current-password" : "new-password"}
                  required
                  minLength={mode === "signup" ? 8 : 1}
                  maxLength={128}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </label>
              {mode === "signup" && (
                <label className="field">
                  <span>Password, once more</span>
                  <input
                    type="password"
                    autoComplete="new-password"
                    required
                    value={confirm}
                    onChange={(e) => setConfirm(e.target.value)}
                  />
                </label>
              )}
              <p className="form-error" role="alert">
                {error}
              </p>
              <button type="submit" className="btn primary" disabled={busy || !serverOnline}>
                {busy && <span className="spinner" />} {mode === "signin" ? "Sign in" : "Create my account"}
              </button>
            </form>
            {googleClientId && (
              <div className="stack tight">
                <p className="muted small" style={{ textAlign: "center" }}>
                  or
                </p>
                <GoogleSignInButton clientId={googleClientId} onCredential={handleGoogleCredential} />
              </div>
            )}
          </>
        )}
        <p className="muted small">
          {mode === "signin" ? (
            <>
              New here? <Link to="/signup">Create an account</Link>
            </>
          ) : (
            <>
              Already have one? <Link to="/signin">Sign in</Link>
            </>
          )}{" "}
          ·{" "}
          <a
            href="/journal"
            onClick={(e) => {
              e.preventDefault();
              useThisDevice();
              navigate("/studio");
            }}
          >
            Use this device without an account
          </a>
        </p>
        {mode === "signup" && (
          <p className="muted small">
            You'll get a Bloom ID (like BLM-7Q4K-2XRD) that friends use to find you. Your photos and journal stay private
            unless you add them to a shared project.
          </p>
        )}
      </div>
    </main>
  );
}
