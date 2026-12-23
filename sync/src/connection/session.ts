// Has the stored Overleaf sign-in expired?
//
// The Socket.IO handshake doesn't say: with an expired session Overleaf accepts it
// and then closes the socket at once, exactly like an outage. An ordinary page
// request does say, by redirecting to the login page.

import { isInsecure } from "../config.js";

export const EXPIRED_MESSAGE = "Overleaf sign-in expired. Run 'leafwright-sync login' to sign in again.";

/** True only when Overleaf clearly answers "not signed in"; an outage or other error is false. */
export async function isSignedOut(baseUrl: string, cookie: string, timeoutMs = 15_000): Promise<boolean> {
  if (isInsecure()) process.env.NODE_TLS_REJECT_UNAUTHORIZED = "0";
  try {
    const res = await fetch(`${baseUrl}/project`, {
      method: "GET",
      redirect: "manual",
      headers: { Cookie: cookie },
      signal: AbortSignal.timeout(timeoutMs),
    });
    await res.body?.cancel();
    if (res.status === 401) return true;
    return res.status >= 300 && res.status < 400 && /\/login(\?|$|\/)/i.test(res.headers.get("location") ?? "");
  } catch {
    return false;
  }
}
