"use strict";

const $ = selector => document.querySelector(selector);
const form = $("#settings");
const field = name => form.elements.namedItem(name);
const roles = ["architect", "developer", "reviewer"];
let state = null;
let catalog = [];
let expiry;
let dirty = false;

// Keep the private launch key out of HTTP URLs, logs and browser history.
if (location.hash) {
  sessionStorage.setItem("key", location.hash.slice(1));
  history.replaceState(null, "", "/");
}

async function api(action, data = {}) {
  const response = await fetch("/api/" + action, {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Session": sessionStorage.getItem("key") || ""},
    body: JSON.stringify({revision: state?.revision, ...data})
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Request failed");
  return result;
}

function node(tag, text, cls = "") {
  const element = document.createElement(tag);
  element.className = cls;
  element.textContent = text;
  return element;
}

function message(target, text, cls = "") {
  target.textContent = text;
  target.className = cls;
}

function errorText(error) {
  return error instanceof TypeError ? "Dashboard unavailable. Check the launcher window." : error.message;
}

function view(edit) {
  if (edit && !$("#preferences").hidden) return;
  if (!edit && dirty && !confirm("Discard unsaved project settings?")) return;
  if (edit && !state) return;
  if (edit && !dirty) fillForm();
  dirty = false;
  $("#overview").hidden = edit;
  $("#preferences").hidden = !edit;
  $(edit ? "#settingsTab" : "#overviewTab").setAttribute("aria-current", "page");
  $(edit ? "#overviewTab" : "#settingsTab").removeAttribute("aria-current");
  window.scrollTo(0, 0);
}

$("#overviewTab").onclick = $("#cancel").onclick = () => view(false);
$("#settingsTab").onclick = $("#setup").onclick = () => view(true);
async function browse(button, action, input, errorBox) {
  button.disabled = true;
  errorBox.hidden = true;
  try {
    const result = await api(action);
    if (result.path && !$("#preferences").hidden) {
      input.value = result.path;
      dirty = true;
    }
  } catch (error) {
    errorBox.textContent = errorText(error);
    errorBox.hidden = false;
  } finally { button.disabled = false; }
}
$("#browse").onclick = () => browse($("#browse"), "browse", field("path"), $("#folderError"));
$("#browseKey").onclick = () => browse($("#browseKey"), "browse-key", field("keyPath"), $("#keyError"));

function showAuth() {
  const app = field("auth").value === "app";
  $("#appFields").hidden = !app;
  $("#envFields").hidden = app;
  for (const key of ["appId", "clientId", "keyPath"]) field(key).disabled = !app;
  field("bot").disabled = app;
  field("bot").required = !app;
  field("keyPath").required = app;
}
field("auth").onchange = showAuth;
form.oninput = () => { dirty = true; };
window.addEventListener("beforeunload", event => {
  if (dirty) { event.preventDefault(); event.returnValue = true; }
});

function renderTasks(tasks) {
  $("#count").textContent = tasks.length;
  $("#empty").hidden = !!tasks.length;
  $("table").hidden = !tasks.length;
  const rows = tasks.map(task => {
    const row = node("tr", "");
    const phase = node("td", task.phase.replaceAll("-", " "));
    if (task.error) phase.append(node("p", task.error, "error"));
    row.append(node("td", "#" + task.issue), phase, node("td", task.attempt),
      node("td", task.pr ? "#" + task.pr : "—"), node("td", task.reviewed?.slice(0, 9) || "—"),
      node("td", task.updated));
    return row;
  });
  $("tbody").replaceChildren(...rows);
}

function idleQuota(status = "Not checked") {
  clearTimeout(expiry);
  $("#quotaStatus").textContent = status;
  const idle = node("div", "", "idle");
  idle.innerHTML = '<svg viewBox="0 0 130 70" aria-hidden="true"><path d="M7 63a58 58 0 0 1 116 0" stroke="#dee9e6" stroke-dasharray="17 16"/><path d="M54 55h8m7 0h8" stroke="#77958c" stroke-width="4"/></svg>';
  idle.append(node("h3", "Usage unavailable"), node("p", "Check Codex to load your quota windows."));
  $("#windows").replaceChildren(idle);
}

function quota(result) {
  const usage = result.usage;
  const remaining = (usage.observed_at + result.max_age) * 1000 - Date.now();
  if (remaining <= 0) return idleQuota("Out of date");
  clearTimeout(expiry);
  expiry = setTimeout(() => idleQuota("Out of date"), remaining);
  $("#quotaStatus").textContent = result.blocked ? "Blocked" : "Within budget";
  const container = $("#windows");
  container.replaceChildren();
  for (const window of usage.windows) {
    if (!Number.isInteger(window.used_percent) || !window.minutes || !window.reset_at) continue;
    const percent = 100 - window.used_percent;
    const minutes = window.minutes;
    const duration = minutes % 1440 === 0 ? minutes / 1440 + "d" :
      minutes % 60 === 0 ? minutes / 60 + "h" : minutes + "m";
    const title = duration + " · " + window.name;
    const row = node("div", "", "row");
    row.append(node("strong", title), node("span", percent + "% left"));
    const meter = document.createElement("meter");
    meter.max = 100;
    meter.value = percent;
    meter.setAttribute("aria-label", title + " remaining");
    const block = node("div", "");
    block.append(row, meter, node("p", "Resets " + new Date(window.reset_at * 1000).toLocaleString()));
    container.append(block);
  }
  if (result.blocked) container.append(node("p", result.blocked, "error"));
}

function render(next) {
  const changed = next.revision !== state?.revision;
  state = next;
  const cfg = state.settings;
  $("#notice").hidden = true;
  $("#settingsTab").disabled = $("#setup").disabled = false;
  $("#pauseButton").hidden = !cfg;
  if (cfg) {
    $("#projectLabel").textContent = state.paused ? "Project paused" : "Project configured";
    $("#projectName").textContent = cfg.github.owner + "/" + cfg.github.name;
    $("#projectInfo").textContent = cfg.project.base_branch + "  ·  " + cfg.project.path;
    $("#setup").firstChild.textContent = "Edit settings";
    $("#pauseButton span").textContent = state.paused ? "Resume" : "Pause";
    $("#pauseButton use").setAttribute("href", state.paused ? "#play" : "#pause");
    $("#reserve").textContent = cfg.budget.reserve_percent + "%";
    $("#buffer").textContent = cfg.budget.safety_buffer_percent + "%";
  } else if (changed) {
    $("#projectLabel").textContent = "Getting started";
    $("#projectName").textContent = "Set up your first project";
    $("#projectInfo").textContent = "Connect a local Git repository and choose your Codex models.";
    $("#setup").firstChild.textContent = "Set up project";
    $("#reserve").textContent = "20%";
    $("#buffer").textContent = "5%";
  }
  if (changed) {
    idleQuota();
    for (const name of ["git", "github"]) {
      $('[data-check="' + name + '"]').disabled = !cfg;
      message($("#" + name + "Result"), !cfg ? "Set up a project first" :
        name === "git" ? "Check branch and working tree" :
          cfg.github.authentication === "app" ? "Check App installation · Read only" : "Check bot permissions · Read only");
    }
    message($("#codexResult"), "Check login, models and quota");
  }
  renderTasks(state.tasks);
}

async function update(action) {
  $("#refresh").disabled = $("#pauseButton").disabled = true;
  try {
    render(await api(action));
  } catch (error) {
    $("#notice").hidden = false;
    $("#notice").textContent = errorText(error);
    if (!state) $("#settingsTab").disabled = $("#setup").disabled = true;
  } finally {
    $("#refresh").disabled = $("#pauseButton").disabled = false;
  }
}

$("#refresh").onclick = () => update("status");
$("#pauseButton").onclick = () => update(state.paused ? "resume" : "pause");

for (const role of roles) {
  const row = node("div", "", "role");
  for (const type of ["model", "reasoning"]) {
    const label = node("label", role[0].toUpperCase() + role.slice(1) + " " + type);
    const input = document.createElement("input");
    input.name = role + "_" + type;
    input.required = true;
    input.autocomplete = "off";
    input.setAttribute("list", type === "model" ? "models" : role + "Options");
    if (type === "model") {
      input.placeholder = "Model ID";
      input.addEventListener("input", updateChoices);
    }
    label.append(input);
    row.append(label);
  }
  const options = document.createElement("datalist");
  options.id = role + "Options";
  row.append(options);
  $("#roles").append(row);
}

function updateChoices() {
  $("#models").replaceChildren(...catalog.map(m => new Option(m.id, m.id)));
  for (const role of roles) {
    const selected = catalog.find(m => m.id === field(role + "_model").value);
    const efforts = selected?.efforts || [];
    $("#" + role + "Options").replaceChildren(...efforts.map(e => new Option(e, e)));
  }
}

function fillForm() {
  const cfg = state.settings;
  form.reset();
  if (cfg) {
    field("path").value = cfg.project.path;
    field("branch").value = cfg.project.base_branch;
    field("owner").value = cfg.github.owner;
    field("repo").value = cfg.github.name;
    field("auth").value = cfg.github.authentication;
    field("appId").value = cfg.github.app_id || "";
    field("clientId").value = cfg.github.client_id || "";
    field("keyPath").value = cfg.github.private_key_path || "";
    field("bot").value = cfg.github.bot || "";
    field("reviewPolicy").value = cfg.github.review_policy;
    field("reviewers").value = cfg.github.authorized_reviewers.join(", ");
    field("reserve").value = cfg.budget.reserve_percent;
    field("buffer").value = cfg.budget.safety_buffer_percent;
    field("generate").checked = cfg.validation.generate_tests;
    field("execute").checked = cfg.validation.run_tests;
  }
  showAuth();
  for (const role of roles) {
    field(role + "_model").value = cfg?.agents[role].model || "";
    field(role + "_reasoning").value = cfg?.agents[role].reasoning || (role === "developer" ? "medium" : "high");
  }
  updateChoices();
  message($("#saveMessage"), "Settings are stored locally.");
}

function values() {
  const read = key => field(key).value.trim();
  const agents = {};
  for (const role of roles) {
    const model = read(role + "_model");
    const reasoning = read(role + "_reasoning");
    if (catalog.length && !catalog.some(m => m.id === model && m.efforts.includes(reasoning)))
      throw new Error("Choose a supported model and reasoning effort for " + role + ".");
    agents[role] = {model, reasoning, provider: state.settings?.agents[role].provider || "codex"};
  }
  const github = {owner: read("owner"), name: read("repo"), authentication: read("auth"),
    review_policy: read("reviewPolicy"),
    authorized_reviewers: read("reviewers").split(",").map(s => s.trim()).filter(Boolean)};
  if (github.authentication === "app") {
    if (!read("appId") && !read("clientId")) throw new Error("Enter an App ID or Client ID.");
    if (read("appId")) github.app_id = Number(read("appId"));
    if (read("clientId")) github.client_id = read("clientId");
    github.private_key_path = read("keyPath");
    if (!/\.pem$/i.test(github.private_key_path) || github.private_key_path.includes("-----"))
      throw new Error("Choose a .pem path. Never paste the private key.");
  } else {
    github.bot = read("bot");
  }
  return {
    project: {path: read("path"), base_branch: read("branch")},
    github,
    agents,
    budget: {reserve_percent: Number(read("reserve")), safety_buffer_percent: Number(read("buffer"))},
    validation: {generate_tests: field("generate").checked, run_tests: field("execute").checked}
  };
}

form.onsubmit = async event => {
  event.preventDefault();
  const button = $(".save button");
  button.disabled = true;
  try {
    render(await api("save", {settings: values()}));
    dirty = false;
    view(false);
  } catch (error) {
    message($("#saveMessage"), errorText(error), "error");
  } finally { button.disabled = false; }
};

async function check(action) {
  const buttons = document.querySelectorAll('[data-check="' + action + '"]');
  const target = $("#" + action + "Result");
  const revision = state?.revision;
  buttons.forEach(b => b.disabled = true);
  message(target, "Checking…");
  if (action === "codex") message($("#catalogMessage"), "Loading available models…");
  try {
    const result = await api(action);
    if (state.revision !== revision) return;
    if (action === "codex") {
      catalog = result.models;
      updateChoices();
      quota(result);
      const note = catalog.length + (catalog.length === 1 ? " model available" : " models available");
      message($("#catalogMessage"), note + ". Choose a model ID in each field.", "success");
      const warning = result.unsupported.length ? " · Check settings for " + result.unsupported.join(", ") : "";
      message(target, "Signed in · " + note + warning, warning ? "error" : "success");
    } else if (action === "git") {
      message(target, "Clean checkout · " + result.base_sha.slice(0, 9), "success");
    } else {
      const approvals = result.required_approvals === null ? "Approval rules unknown" :
        result.required_approvals + (result.required_approvals === 1 ? " approval required" : " approvals required");
      const missing = result.app?.missing_write_permissions || [];
      const flags = [result.bot, result.protected ? "Protected" : "Unprotected", approvals,
        result.issues_enabled ? "Issues enabled" : "Issues disabled"];
      if (result.app) {
        flags.push(missing.length ? "Missing write access to " + missing.join(", ") :
          "App grants confirmed");
      }
      for (const [login, role] of Object.entries(result.reviewer_roles || {})) {
        flags.push(login + " (" + role + ")");
      }
      flags.push("Writes untested");
      message(target, flags.filter(Boolean).join(" · "));
    }
  } catch (error) {
    if (state?.revision !== revision) return;
    message(target, errorText(error), "error");
    if (action === "codex") {
      catalog = [];
      updateChoices();
      idleQuota("Check failed");
      message($("#catalogMessage"), errorText(error), "error");
    }
  } finally { buttons.forEach(b => b.disabled = action !== "codex" && !state?.settings); }
}

document.querySelectorAll("[data-check]").forEach(b => b.onclick = () => check(b.dataset.check));
idleQuota();
update("status");
