/**
 * Email sign-up / sign-in through Neon Auth (managed Better Auth).
 *
 * The browser talks to Neon Auth directly with the Neon SDK, then hands Bloom's
 * backend a short-lived Neon Auth JWT (`token()`). The backend verifies it against
 * the branch's JWKS and starts the usual Bloom session cookie, so the rest of the
 * app keeps working with Bloom accounts. The SDK is loaded only when needed.
 */
import { api } from "./api";

async function loadClient(url: string) {
  const { createAuthClient } = await import("@neon/auth");
  return createAuthClient(url); // default vanilla Better Auth adapter
}

type NeonAuthClient = Awaited<ReturnType<typeof loadClient>>;

let clientPromise: Promise<NeonAuthClient> | null = null;
let clientUrl = "";

function neonAuthClient(url: string): Promise<NeonAuthClient> {
  if (!clientPromise || clientUrl !== url) {
    clientUrl = url;
    clientPromise = loadClient(url);
    clientPromise.catch(() => {
      clientPromise = null;
    });
  }
  return clientPromise;
}

/**
 * The signed-in user's Neon Auth JWT. The SDK registers Better Auth's JWT client, so
 * `token()` exists at runtime even though the vanilla client's types omit it; the SDK's
 * own fallback is `getSession()`, whose `session.token` it replaces with the JWT.
 */
async function sessionJwt(client: NeonAuthClient): Promise<string | undefined> {
  const withToken = client as unknown as {
    token?: () => Promise<{ data?: { token?: string } | null; error?: unknown }>;
  };
  if (typeof withToken.token === "function") {
    const { data, error } = await withToken.token();
    if (error) throw error;
    if (data?.token) return data.token;
  }
  const { data, error } = await client.getSession();
  if (error) throw error;
  return data?.session?.token;
}

function failure(error: unknown, fallback: string): Error {
  if (error && typeof error === "object" && "message" in error) {
    const message = (error as { message?: unknown }).message;
    if (typeof message === "string" && message.trim()) return new Error(message);
  }
  return new Error(fallback);
}

/** Signs up or signs in with email and password; returns a Neon Auth JWT for the Bloom backend. */
export async function neonEmailAuth(
  url: string,
  mode: "signin" | "signup",
  input: { email: string; password: string; name?: string },
): Promise<string> {
  const client = await neonAuthClient(url).catch(() => {
    throw new Error("Email sign-in couldn't load. Check your connection and try again.");
  });
  const fallback = mode === "signup" ? "Couldn't create your account." : "That email and password don't match.";
  let result: { error?: unknown } | undefined;
  try {
    result =
      mode === "signup"
        ? await client.signUp.email({
            email: input.email,
            password: input.password,
            name: input.name?.trim() || input.email.split("@")[0],
          })
        : await client.signIn.email({ email: input.email, password: input.password });
  } catch (error) {
    throw failure(error, fallback);
  }
  if (result?.error) throw failure(result.error, fallback);

  let token: string | undefined;
  try {
    token = await sessionJwt(client);
  } catch (error) {
    throw failure(error, "Signed in, but Neon Auth didn't return a session token. Try again.");
  }
  if (!token) throw new Error("Signed in, but Neon Auth didn't return a session token. Try again.");
  return token;
}

/** Ends the Neon Auth session too (best effort; the Bloom session is what the app uses). */
export async function neonSignOut(): Promise<void> {
  try {
    let promise = clientPromise;
    if (!promise) {
      const { neon_auth_url } = await api<{ neon_auth_url: string | null }>("/api/auth/config");
      if (!neon_auth_url) return;
      promise = neonAuthClient(neon_auth_url);
    }
    await (await promise).signOut();
  } catch {
    // Nothing to do: there may be no Neon Auth session (username accounts).
  }
}
