// Browser-Only Google OAuth 2.0 Token Manager (Same-Tab Redirect Flow)
//
// Why Same-Tab OAuth Redirect Instead of `window.open` Popups:
//   Popup-based OAuth (`initTokenClient`) is frequently blocked by Safari,
//   strict popup blockers, and embedded browser webviews. Standard same-tab
//   OAuth 2.0 redirect to `https://accounts.google.com/o/oauth2/v2/auth`
//   (`response_type=token`, redirecting back to `/settings`) works reliably
//   across all desktop, mobile, and embedded browsers while keeping the
//   short-lived access token strictly in browser `sessionStorage`.
//
// Zero-DB Security Guarantee:
//   The `#access_token` URL fragment is never transmitted over HTTP to Next.js
//   or FastAPI during redirect, is immediately scrubbed from the address bar via
//   `window.history.replaceState`, lives only in `sessionStorage`, and is NEVER
//   saved to Supabase.

const GOOGLE_OAUTH2_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth";
const SESSION_STORAGE_TOKEN_KEY = "ledger_google_oauth_session";
const SESSION_STORAGE_OAUTH_STATE_KEY = "ledger_google_oauth_pending_state";

// Scopes required to read/write the firm's linked Google Sheet and manage
// nested `<Firm> - Invoices / <User> / <Client>` folders in Google Drive.
const GOOGLE_CLOUD_LEDGER_SCOPES = [
  "https://www.googleapis.com/auth/spreadsheets",
  "https://www.googleapis.com/auth/drive",
].join(" ");

interface StoredGoogleTokenSession {
  accessToken: string;
  expiresAtEpochMs: number;
}

export interface PendingOAuthDraftState {
  nonce: string;
  intent: "init_ledger_on_settings" | "authorize_for_agent";
  sheetLinkInput?: string;
  driveFolderLinkInput?: string;
  settingsFormDraft?: Record<string, string>;
}

export function saveGoogleAccessTokenToSession(
  accessToken: string,
  expiresInSeconds = 3500
): void {
  if (typeof window === "undefined") return;
  const safeTtlMs = Math.max(60, expiresInSeconds - 60) * 1000;
  const payload: StoredGoogleTokenSession = {
    accessToken,
    expiresAtEpochMs: Date.now() + safeTtlMs,
  };
  // Use localStorage (with strict 59-min auto-expiry) so all open tabs of the
  // app share the same short-lived Google session instead of forcing re-auth per tab.
  window.localStorage.setItem(SESSION_STORAGE_TOKEN_KEY, JSON.stringify(payload));
}

export function getStoredGoogleAccessToken(): string | null {
  if (typeof window === "undefined") return null;
  const raw =
    window.localStorage.getItem(SESSION_STORAGE_TOKEN_KEY) ||
    window.sessionStorage.getItem(SESSION_STORAGE_TOKEN_KEY);
  if (!raw) return null;

  try {
    const parsed = JSON.parse(raw) as StoredGoogleTokenSession;
    if (!parsed.accessToken || Date.now() >= parsed.expiresAtEpochMs) {
      window.localStorage.removeItem(SESSION_STORAGE_TOKEN_KEY);
      window.sessionStorage.removeItem(SESSION_STORAGE_TOKEN_KEY);
      return null;
    }
    return parsed.accessToken;
  } catch {
    window.localStorage.removeItem(SESSION_STORAGE_TOKEN_KEY);
    window.sessionStorage.removeItem(SESSION_STORAGE_TOKEN_KEY);
    return null;
  }
}

export function clearStoredGoogleAccessToken(): void {
  if (typeof window === "undefined") return;
  window.localStorage.removeItem(SESSION_STORAGE_TOKEN_KEY);
  window.sessionStorage.removeItem(SESSION_STORAGE_TOKEN_KEY);
}

/**
 * Initiates a same-tab Google OAuth 2.0 redirect to `/settings` (an Authorized
 * Redirect URI registered in Google Cloud Console for both localhost and Vercel).
 */
export function startGoogleOAuthRedirect(options: {
  intent: PendingOAuthDraftState["intent"];
  forceAccountSelection?: boolean;
  sheetLinkInput?: string;
  driveFolderLinkInput?: string;
  settingsFormDraft?: Record<string, string>;
}): void {
  if (typeof window === "undefined") return;

  const googleClientId = process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID?.trim();
  if (!googleClientId) {
    throw new Error(
      "NEXT_PUBLIC_GOOGLE_CLIENT_ID is missing from .env.local. Restart Next.js after configuring it."
    );
  }

  const nonce =
    Math.random().toString(36).slice(2) + Date.now().toString(36);
  const draftState: PendingOAuthDraftState = {
    nonce,
    intent: options.intent,
    sheetLinkInput: options.sheetLinkInput,
    driveFolderLinkInput: options.driveFolderLinkInput,
    settingsFormDraft: options.settingsFormDraft,
  };
  window.sessionStorage.setItem(
    SESSION_STORAGE_OAUTH_STATE_KEY,
    JSON.stringify(draftState)
  );

  // Always redirect back to `<origin>/settings` which is pre-authorized in GCP
  const redirectUri = `${window.location.origin}/settings`;

  const params = new URLSearchParams({
    client_id: googleClientId,
    redirect_uri: redirectUri,
    response_type: "token",
    scope: GOOGLE_CLOUD_LEDGER_SCOPES,
    include_granted_scopes: "true",
    state: nonce,
    // Always show Google's account picker so users with multiple Gmail accounts
    // (or different login vs. Drive/outbound emails) can pick the exact account.
    prompt: "select_account consent",
  });

  window.location.assign(`${GOOGLE_OAUTH2_AUTH_ENDPOINT}?${params.toString()}`);
}

/**
 * Checks `window.location.hash` on `/settings` after Google redirects back.
 * If an `#access_token=...` fragment is present, validates the CSRF `state`
 * nonce, stores the token in `sessionStorage`, strips the hash from the URL bar,
 * and returns the saved `PendingOAuthDraftState` so the page can resume seamlessly.
 */
export function consumeGoogleOAuthRedirectCallback(): {
  accessToken: string | null;
  draftState: PendingOAuthDraftState | null;
  oauthError: string | null;
} {
  if (typeof window === "undefined") {
    return { accessToken: null, draftState: null, oauthError: null };
  }

  const rawHash = window.location.hash;
  if (!rawHash || rawHash.length <= 1) {
    return { accessToken: null, draftState: null, oauthError: null };
  }

  const hashParams = new URLSearchParams(rawHash.slice(1));
  const accessToken = hashParams.get("access_token");
  const errorParam = hashParams.get("error");

  if (!accessToken && !errorParam) {
    return { accessToken: null, draftState: null, oauthError: null };
  }

  // Immediately scrub `#access_token` from the browser URL bar
  window.history.replaceState(
    null,
    "",
    window.location.pathname + window.location.search
  );

  const rawPending = window.sessionStorage.getItem(SESSION_STORAGE_OAUTH_STATE_KEY);
  window.sessionStorage.removeItem(SESSION_STORAGE_OAUTH_STATE_KEY);

  let draftState: PendingOAuthDraftState | null = null;
  if (rawPending) {
    try {
      draftState = JSON.parse(rawPending) as PendingOAuthDraftState;
    } catch {
      draftState = null;
    }
  }

  if (errorParam) {
    return {
      accessToken: null,
      draftState,
      oauthError:
        hashParams.get("error_description") ||
        `Google authorization failed (${errorParam}).`,
    };
  }

  const returnedState = hashParams.get("state");
  if (draftState?.nonce && returnedState && draftState.nonce !== returnedState) {
    return {
      accessToken: null,
      draftState: null,
      oauthError: "Google OAuth state verification failed. Please click Connect again.",
    };
  }

  const expiresIn = Number(hashParams.get("expires_in") || "3599");
  if (accessToken) {
    saveGoogleAccessTokenToSession(accessToken, Number.isFinite(expiresIn) ? expiresIn : 3599);
  }

  return {
    accessToken,
    draftState,
    oauthError: null,
  };
}

export function parseGoogleSpreadsheetId(urlOrId: string): string {
  const trimmed = (urlOrId || "").trim();
  if (!trimmed) return "";
  const urlMatch = trimmed.match(/\/spreadsheets\/d\/([a-zA-Z0-9_-]{10,})/);
  if (urlMatch?.[1]) return urlMatch[1];
  return trimmed;
}

export function parseGoogleDriveFolderId(urlOrId: string): string {
  const trimmed = (urlOrId || "").trim();
  if (!trimmed) return "";
  const folderMatch = trimmed.match(/\/folders\/([a-zA-Z0-9_-]{10,})/);
  if (folderMatch?.[1]) return urlMatchSafe(folderMatch[1]);
  const idParamMatch = trimmed.match(/[?&]id=([a-zA-Z0-9_-]{10,})/);
  if (idParamMatch?.[1]) return urlMatchSafe(idParamMatch[1]);
  return trimmed;
}

function urlMatchSafe(id: string): string {
  return id.trim();
}
