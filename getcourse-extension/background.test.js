"use strict";
const assert = require("node:assert/strict");
const { beforeEach, test } = require("node:test");

process.env.SUPABASE_URL = "https://project.example.com";

const store = {};
globalThis.chrome = {
  storage: {
    local: {
      get: async (key) => ({ [key]: store[key] }),
      set: async (values) => Object.assign(store, values),
      remove: async (key) => delete store[key],
    },
  },
  runtime: { onMessage: { addListener() {} } },
};
const { handle } = require("./background");

const session = (n) => ({ access_token: `access-${n}`, refresh_token: `refresh-${n}` });
let requests, validToken, refreshReply;

function deferred() {
  let resolve;
  const promise = new Promise((done) => (resolve = done));
  return { promise, resolve };
}

const reply = (status, body) => new Response(JSON.stringify(body), { status });

beforeEach(async () => {
  requests = [];
  validToken = "access-1";
  refreshReply = () => {
    validToken = "access-2";
    return reply(200, { session: session(2) });
  };
  globalThis.fetch = async (url, { headers, body }) => {
    const name = new URL(url).pathname.split("/").pop();
    requests.push(name);
    if (name === "auth-signin") return reply(200, { session: session(1), user: {} });
    if (name === "auth-refresh-token") {
      assert.equal(headers.Authorization, undefined);
      assert.deepEqual(JSON.parse(body), { refresh_token: "refresh-1" });
      return refreshReply();
    }
    if (headers.Authorization !== `Bearer ${validToken}`) return reply(401, { error: "expired" });
    return reply(200, { user: { email: "me@example.com" }, prompts: [] });
  };
  await handle({ action: "signIn", payload: { email: "me@example.com", password: "secret" } });
  requests = [];
});

test("calls that fail together share one refresh and are repeated", async () => {
  validToken = "none";
  const results = await Promise.all([
    handle({ action: "loadAllPrompts" }),
    handle({ action: "listGetCourseAccounts" }),
  ]);
  assert.deepEqual(
    results.map((result) => result.success),
    [true, true],
  );
  assert.equal(requests.filter((name) => name === "auth-refresh-token").length, 1);
});

test("a rejected refresh signs the user out", async () => {
  validToken = "none";
  refreshReply = () => reply(400, { error: "invalid refresh token" });
  assert.deepEqual(await handle({ action: "getSession" }), { success: true, session: null });
});

test("a late answer to the previous user does not start a second refresh for the next one", async () => {
  const late = deferred();
  const answer = globalThis.fetch;
  globalThis.fetch = (...call) => late.promise.then(() => answer(...call));
  const old = handle({ action: "loadAllPrompts" });
  await new Promise(setImmediate);
  globalThis.fetch = answer;
  await handle({ action: "signIn", payload: { email: "b@example.com", password: "b" } });

  const renewal = deferred();
  const renew = refreshReply;
  refreshReply = () => renewal.promise.then(renew);
  validToken = "none";
  requests = [];
  const first = handle({ action: "loadAllPrompts" });
  await new Promise(setImmediate);
  late.resolve();
  assert.equal((await old).success, false);
  const second = handle({ action: "loadAllPrompts" });
  await new Promise(setImmediate);
  renewal.resolve();

  assert.deepEqual([(await first).success, (await second).success], [true, true]);
  assert.equal(requests.filter((name) => name === "auth-refresh-token").length, 1);
});

test("a request of the previous user is not repeated for the next one", async () => {
  validToken = "none";
  refreshReply = async () => {
    await handle({ action: "signIn", payload: { email: "b@example.com", password: "b" } });
    validToken = "access-1";
    return reply(200, { session: session(2) });
  };
  requests = [];
  const result = await handle({ action: "savePrompt", payload: { lesson_id: "7" } });
  assert.equal(result.success, false);
  assert.equal(requests.filter((name) => name === "save-prompt").length, 1);
  const kept = JSON.parse(store["supabase.auth.token"]).currentSession;
  assert.equal(kept.access_token, "access-1");
});

test("a server failure during a refresh keeps the session", async () => {
  validToken = "none";
  refreshReply = () => reply(503, {});
  const { session: kept } = await handle({ action: "getSession" });
  assert.equal(kept.refresh_token, "refresh-1");
});

test("sign out clears the session even if the server is down", async () => {
  globalThis.fetch = async () => {
    throw new TypeError("offline");
  };
  await handle({ action: "signOut" });
  assert.equal((await handle({ action: "getSession" })).session, null);
});

test("passwords and tokens are not logged", async (t) => {
  const logged = [];
  for (const method of ["log", "warn", "error"]) {
    t.mock.method(console, method, (...values) => logged.push(JSON.stringify(values)));
  }
  await handle({ action: "signIn", payload: { email: "me@example.com", password: "secret" } });
  await handle({ action: "saveGetCourseAccount", payload: { password: "secret" } });
  await handle({ action: "deletePrompt", payload: {} });
  assert.doesNotMatch(logged.join(), /secret|access-|refresh-/);
});

test("unknown actions are rejected", async () => {
  assert.equal((await handle({ action: "toString" })).success, false);
});
