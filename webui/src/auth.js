/**
 * Auth module — Token management and authenticated fetch.
 *
 * Handles auth token acquisition from Tauri IPC, localStorage, or server,
 * with automatic 401 retry.
 */

let _cachedAuthToken = null;
let _tokenFetchPromise = null;

export async function getAuthToken() {
  if (_cachedAuthToken) return _cachedAuthToken;
  if (_tokenFetchPromise) return _tokenFetchPromise;
  _tokenFetchPromise = _getAuthTokenImpl();
  try {
    return await _tokenFetchPromise;
  } finally {
    _tokenFetchPromise = null;
  }
}

async function _getAuthTokenImpl() {
  // Try Tauri IPC (desktop)
  try {
    if (window.__TAURI__?.core?.invoke) {
      const t = (await window.__TAURI__.core.invoke("get_auth_token") || "").trim();
      if (t) { _cachedAuthToken = t; return t; }
    }
  } catch (e) {
    console.warn("Could not fetch token via Tauri:", e);
  }
  // Fallback: localStorage (web browser)
  const stored = (localStorage.getItem("CORTEX_API_KEY") || "").trim();
  if (stored) { _cachedAuthToken = stored; return stored; }
  // Auto-fetch from server (localhost only, exempt from auth middleware)
  return _fetchTokenFromServer();
}

async function _fetchTokenFromServer() {
  try {
    const resp = await fetch("/v1/auth/token");
    if (resp.ok) {
      const data = await resp.json();
      const t = (data.token || "").trim();
      if (t) {
        _cachedAuthToken = t;
        localStorage.setItem("CORTEX_API_KEY", t);
        return t;
      }
    }
  } catch (e) {
    console.warn("Could not auto-fetch auth token:", e);
  }
  return "";
}

export function invalidateAuthToken() {
  _cachedAuthToken = null;
  localStorage.removeItem("CORTEX_API_KEY");
}

export function setCachedAuthToken(token) {
  _cachedAuthToken = token || null;
}

/**
 * Authenticated fetch wrapper with automatic 401 retry.
 */
export async function apiFetch(url, options = {}) {
  const token = await getAuthToken();
  const headers = new Headers(options.headers || {});
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const response = await fetch(url, { ...options, headers });
  if (response.status === 401 && token) {
    invalidateAuthToken();
    const freshToken = await _fetchTokenFromServer();
    if (freshToken && freshToken !== token) {
      const retryHeaders = new Headers(options.headers || {});
      retryHeaders.set("Authorization", `Bearer ${freshToken}`);
      return fetch(url, { ...options, headers: retryHeaders });
    }
  }
  return response;
}

/**
 * Build an authenticated EventSource URL (appends token as query param).
 */
export async function apiEventSourceURL(url) {
  const token = await getAuthToken();
  if (token) {
    const sep = url.includes("?") ? "&" : "?";
    return `${url}${sep}token=${encodeURIComponent(token)}`;
  }
  return url;
}
