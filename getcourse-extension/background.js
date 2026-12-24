"use strict";
const { callFunction, clearSession, getSession, saveSession } = require("./api");

const actions = {
  async signUp({ email, password }) {
    const { user, session } = await callFunction("auth-signup", "POST", {
      body: { email, password },
    });
    // There is no session until the email is confirmed.
    if (session) await saveSession(session);
    return { data: { user, session } };
  },

  async signIn({ email, password }) {
    const { user, session } = await callFunction("auth-signin", "POST", {
      body: { email, password },
    });
    await saveSession(session);
    return { data: { user, session } };
  },

  async signOut() {
    try {
      if (await getSession()) await callFunction("auth-signout", "POST");
    } finally {
      await clearSession();
    }
  },

  async getSession() {
    if (!(await getSession())) return { session: null };
    let user = null;
    try {
      ({ user } = await callFunction("auth-get-user"));
    } catch (error) {
      console.warn("The user could not be loaded:", error.message);
    }
    // Read again: the call may have renewed the session or found that it has ended.
    const session = await getSession();
    return { session: session && { ...session, user } };
  },

  async loadPrompt({ lessonId }) {
    try {
      const { prompt_text: promptText } = await callFunction("get-prompt", "GET", {
        params: { lesson_id: String(lessonId) },
      });
      return typeof promptText === "string"
        ? { promptText, notFound: false }
        : { promptText: "", notFound: true };
    } catch (error) {
      if (error.status === 404 || /not found/i.test(error.message)) return { notFound: true };
      throw error;
    }
  },

  loadAllPrompts: () => callFunction("get-prompts"),

  savePrompt: (prompt) => callFunction("save-prompt", "POST", { body: prompt }),

  async deletePrompt({ lessonId }) {
    if (!lessonId || lessonId === "default") throw new Error("Invalid lessonId");
    return callFunction("delete-prompt", "DELETE", { params: { lesson_id: lessonId } });
  },

  listGetCourseAccounts: () => callFunction("get-gc-accounts"),

  saveGetCourseAccount: (account) => callFunction("manage-gc-account", "POST", { body: account }),

  async deleteGetCourseAccount({ accountId }) {
    if (!accountId) throw new Error("Account ID required");
    return callFunction("delete-gc-account", "DELETE", { params: { account_id: accountId } });
  },

  async listCourseVariables({ getcourse_account_id }) {
    if (!getcourse_account_id) throw new Error("Account ID required");
    return callFunction("list-course-variables", "GET", { params: { getcourse_account_id } });
  },

  async saveCourseVariable(variable) {
    const { variable_id, getcourse_account_id, variable_name, variable_value } = variable;
    if (!getcourse_account_id || !variable_name || variable_value === undefined) {
      throw new Error("Missing required fields for saveCourseVariable");
    }
    const method = variable_id ? "PUT" : "POST";
    return callFunction("save-course-variable", method, { body: variable });
  },

  async deleteCourseVariable({ variable_id }) {
    if (!variable_id) throw new Error("Variable ID required");
    return callFunction("delete-course-variable", "DELETE", { params: { variable_id } });
  },
};

async function handle({ action, payload }) {
  try {
    if (!Object.hasOwn(actions, action)) throw new Error("Unknown action");
    return { success: true, ...(await actions[action](payload ?? {})) };
  } catch (error) {
    console.error(`${action} failed:`, error.message);
    return { success: false, error: error.message };
  }
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  handle(message).then(sendResponse);
  return true; // the answer comes later
});

module.exports = { handle };
