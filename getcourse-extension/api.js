"use strict";
// The signed-in session and calls to the Supabase Edge Functions.
// Nothing here logs request or response bodies: they hold passwords and tokens.
const { SUPABASE_URL } = require("./config");

const SESSION_KEY = "supabase.auth.token";
const PUBLIC_FUNCTIONS = ["auth-signin", "auth-signup", "auth-refresh-token"];

let refreshing = null;

async function getSession() {
  const stored = (await chrome.storage.local.get(SESSION_KEY))[SESSION_KEY];
  return stored ? JSON.parse(stored).currentSession : null;
}

/** `login` stays the same when the token is renewed and tells one sign-in from the next. */
async function saveSession(session, login = crypto.randomUUID()) {
  const value = JSON.stringify({
    currentSession: { ...session, login },
    expiresAt: session.expires_at,
  });
  await chrome.storage.local.set({ [SESSION_KEY]: value });
}

async function clearSession() {
  await chrome.storage.local.remove(SESSION_KEY);
}

async function callFunction(name, method = "GET", { body, params } = {}) {
  if (PUBLIC_FUNCTIONS.includes(name)) return send(name, method, { body, params });

  const session = await getSession();
  if (!session) throw new Error("User not authenticated");
  try {
    return await send(name, method, { body, params, token: session.access_token });
  } catch (error) {
    if (error.status !== 401) throw error;
  }
  const token = await freshToken(session);
  return send(name, method, { body, params, token });
}

/** Calls that fail together share one refresh: a refresh token works only once. */
function freshToken(expired) {
  if (!refreshing || refreshing.login !== expired.login) {
    const started = { login: expired.login };
    started.token = refresh(expired).finally(() => {
      if (refreshing === started) refreshing = null;
    });
    refreshing = started;
  }
  return refreshing.token;
}

/** Someone else may have signed in while the server was answering. */
async function sessionOf(login) {
  const session = await getSession();
  if (!session || session.login !== login) throw new Error("User not authenticated");
  return session;
}

async function refresh(expired) {
  const session = await sessionOf(expired.login);
  // Another call has already finished the refresh.
  if (session.access_token !== expired.access_token) return session.access_token;
  let renewed;
  try {
    ({ session: renewed } = await send("auth-refresh-token", "POST", {
      body: { refresh_token: session.refresh_token },
    }));
  } catch (error) {
    await sessionOf(session.login);
    // A network or server failure says nothing about the session.
    if (error.status >= 400 && error.status < 500) await clearSession();
    throw error;
  }
  await sessionOf(session.login);
  await saveSession(renewed, session.login);
  return renewed.access_token;
}

async function send(name, method, { body, params, token }) {
  const query = params ? `?${new URLSearchParams(params)}` : "";
  const headers = { "Content-Type": "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(`${SUPABASE_URL}/functions/v1/${name}${query}`, {
    method,
    headers,
    body: body && JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({ error: "The answer is not JSON" }));
  if (!response.ok || result.error) {
    const error = new Error(result.error || `${name} failed with status ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return result;
}

module.exports = { callFunction, clearSession, getSession, saveSession };
