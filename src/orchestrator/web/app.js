"use strict";

const $ = selector => document.querySelector(selector);
const form = $("#settings");
const field = name => form.elements.namedItem(name);
const roles = ["architect", "developer", "reviewer"];
let state = null;
let catalog = [];
let expiry;
let dirty = false;
let running = false;
let watching = false;
let cycling = false;
let queueTimer;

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

function view(edit, chat = false) {
  if (edit && !$("#preferences").hidden) return;
  if (!edit && dirty && !confirm("Discard unsaved project settings?")) return;
  if (edit && !state) return;
  if (edit && !dirty) fillForm();
  dirty = false;
  $("#overview").hidden = edit || chat;
  $("#architect").hidden = !chat;
  $("#preferences").hidden = !edit;
  for (const tab of document.querySelectorAll("nav button")) tab.removeAttribute("aria-current");
  $(edit ? "#settingsTab" : chat ? "#architectTab" : "#overviewTab").setAttribute("aria-current", "page");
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
  $("#autoAcceptRow").hidden = !app;
  $("#envFields").hidden = app;
  for (const key of ["appId", "clientId", "keyPath"]) field(key).disabled = !app;
  field("bot").disabled = app;
  field("bot").required = !app;
  field("keyPath").required = app;
}
field("auth").onchange = showAuth;
function reviewerSettings() {
  field("reviewers").required = field("requestReviews").checked || field("reviewPolicy").value === "listed";
}
field("requestReviews").onchange = field("reviewPolicy").onchange = reviewerSettings;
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
    const id = node("td", "");
    const pr = node("td", "—");
    const repo = state.settings.github;
    function link(kind, number) {
      const a = node("a", "#" + number);
      a.href = "https://github.com/" + repo.owner + "/" + repo.name + "/" + kind + "/" + number;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      return a;
    }
    if (task.issue < 0) {
      const button = node("button", "Preview " + -task.issue);
      button.disabled = running;
      button.onclick = () => showPreview(task.issue);
      id.append(button);
    } else id.append(link("issues", task.issue));
    if (task.pr) pr.replaceChildren(link("pull", task.pr));
    row.append(id, phase, node("td", task.attempt),
      pr, node("td", task.reviewed?.slice(0, 9) || "—"),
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
  $("#architectTab").disabled = !cfg;
  $("#openPreview").hidden = !cfg;
  $("#openIssue").hidden = cfg?.github.authentication !== "app";
  $("#queue").hidden = $("#openIssue").hidden;
  $("#mergeHint").textContent = cfg?.github.allow_auto_accept ? "Automatic merge for ai:auto-accept" : "Human approval and merge required";
  if (changed) stopQueue();
  $("#setup").classList.toggle("primary", !cfg);
  if (!cfg) $("#previewPanel").hidden = true;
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
  runControls();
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

let publishing = false;
const previewInfo = $("#runInfo").textContent;
function runControls() {
  const busy = running || state?.tasks.some(t => t.claimed);
  $("#runPreview").disabled = !!(state?.paused || busy);
  $("#previewHint").textContent = state?.paused ? "Resume the project to start work." :
    busy ? "Worker active. You can pause the project." : "Uses your Codex subscription.";
  $("#openPreview").disabled = $("#openIssue").disabled = running;
  $("#loadTask").disabled = $("#paths").disabled = running;
  $("#task").disabled = running || publishing;
  $("#issue").disabled = running || !publishing;
  $("#issueAction").disabled = running || !publishing;
  $("#cycle").disabled = watching || cycling || running || !!state?.paused;
  $("#watch").disabled = !watching && (cycling || !!state?.paused);
}

function stopQueue() {
  watching = false;
  clearTimeout(queueTimer);
  $("#watch").textContent = "Start polling";
  message($("#queueInfo"), "Polling off");
  runControls();
}

async function processQueue(repeat) {
  if (cycling) return;
  const revision = state.revision;
  cycling = true;
  runControls();
  message($("#queueInfo"), "Checking queued work…");
  try {
    const cfg = state.settings.github;
    const {results} = await api("cycle", {publish: cfg.owner + "/" + cfg.name, confirm: true});
    await update("status");
    if (revision !== state.revision) return;
    const failures = results.filter(r => r.error);
    if (failures.length) {
      stopQueue();
      message($("#queueInfo"), failures.map(r => "#" + r.issue + " · " + r.error).join(", "), "error");
    } else {
      message($("#queueInfo"), (watching ? "Polling" : "Checked") + " · " + new Date().toLocaleTimeString());
    }
  } catch (error) {
    stopQueue();
    message($("#queueInfo"), errorText(error), "error");
  } finally {
    cycling = false;
    runControls();
    if (repeat && watching) queueTimer = setTimeout(() => processQueue(true), state.pollSeconds * 1000);
  }
}

function startQueue(repeat) {
  if (watching) return stopQueue();
  const repo = state.settings.github;
  const target = repo.owner + "/" + repo.name;
  if (!confirm((repeat ? "Poll" : "Process") + " enrolled work for " + target +
      " with up to " + state.workers + " worker(s)? This can consume Codex quota and publish issues, branches, draft PRs and advisory reviews. " + $("#mergeHint").textContent)) return;
  watching = repeat;
  if (repeat) $("#watch").textContent = "Stop polling";
  processQueue(repeat);
}
$("#cycle").onclick = () => startQueue(false);
$("#watch").onclick = () => startQueue(true);
$("#labels").onclick = async () => {
  const cfg = state.settings.github;
  const publish = cfg.owner + "/" + cfg.name;
  if (!confirm("Create missing ai: issue labels in " + publish + "?")) return;
  $("#labels").disabled = true;
  try {
    await api("labels", {publish, confirm: true});
    message($("#queueInfo"), "Issue labels ready", "success");
  } catch (error) {
    message($("#queueInfo"), errorText(error), "error");
  } finally { $("#labels").disabled = false; }
};
$("#issueAction").onchange = () => {
  $("#runPreview span").textContent = $("#issueAction").value === "plan" ? "Plan feature" : "Run issue";
};

function openRun(live) {
  publishing = live;
  $("#issueAction").value = "run";
  $("#previewPanel").hidden = false;
  $("#openPreview").setAttribute("aria-expanded", String(!live));
  $("#taskLabel").hidden = $("#loadTask").hidden = live;
  $("#issueLabel").hidden = !live;
  $("#runTitle").textContent = live ? "Run GitHub issue" : "Local preview";
  $("#runInfo").textContent = live ?
    "Codex receives the issue, selected files and root AGENTS.md. The App can update labels, post questions, push an issue branch and open a draft PR for review. " + $("#mergeHint").textContent : previewInfo;
  $("#runPreview span").textContent = live ? "Run issue" : "Run preview";
  $("#previewResult").hidden = true;
  message($("#previewStatus"), "");
  runControls();
  $("#previewPanel").scrollIntoView({block: "nearest"});
}
$("#openPreview").onclick = () => openRun(false);
$("#openIssue").onclick = () => openRun(true);
$("#closePreview").onclick = () => {
  $("#previewPanel").hidden = true;
  $("#openPreview").setAttribute("aria-expanded", "false");
};
$("#loadTask").onclick = () => $("#taskFile").click();
$("#taskFile").onchange = async event => {
  const file = event.target.files[0];
  if (!file) return;
  event.target.value = "";
  try {
    if (file.size > 64000 || !/\.(json|md|txt)$/i.test(file.name)) throw new Error("Choose a small JSON, Markdown or text file.");
    const text = await file.text();
    if (text.length > 16000 || text.includes("PRIVATE KEY-----")) throw new Error("Check the task length and remove any secrets.");
    $("#task").value = text;
    message($("#previewStatus"), "");
  } catch (error) { message($("#previewStatus"), errorText(error), "error"); }
};

function showResult(task) {
  const title = task.issue < 0 ? "Preview " + -task.issue : "Issue #" + task.issue;
  const status = [title, task.phase.replaceAll("-", " "), task.error, task.pr && "PR #" + task.pr];
  message($("#previewStatus"), status.filter(Boolean).join(" · "), task.error ? "error" : "success");
  $("#previewResult").hidden = false;
  $("#previewSummary").textContent = task.summary || "";
  $("#previewPath").textContent = task.worktree || "";
  $("#previewDiff").hidden = !task.diff;
  $("#previewDiff").textContent = task.diff || "";
}

async function showPreview(issue) {
  if (running) return;
  openRun(false);
  try { showResult(await api("preview-details", {issue})); }
  catch (error) { message($("#previewStatus"), errorText(error), "error"); }
}

$("#previewForm").onsubmit = async event => {
  event.preventDefault();
  if (running || state.paused) return;
  const files = $("#paths").value.split(/[\n,]/).map(s => s.trim()).filter(Boolean);
  const cfg = state.settings.github;
  const publish = cfg.owner + "/" + cfg.name;
  const issue = Number($("#issue").value);
  const mode = $("#issueAction").value;
  const action = publishing && mode === "plan" ? "Plan #" + issue + " and publish backlog issues to " + publish + " for human release" :
    publishing ? "Run #" + issue + " and publish changes to " + publish + " through a draft PR" :
    "Create a local preview without GitHub writes";
  if (!confirm(action + " using your Codex quota?\nEditable files: " + files.join(", "))) return;
  running = true;
  runControls();
  $("#closePreview").disabled = true;
  $("#previewResult").hidden = true;
  message($("#previewStatus"), "Checking project and quota…");
  const timer = setInterval(async () => {
    try {
      const current = await api("status");
      if (!running || current.revision !== state.revision) return;
      renderTasks(current.tasks);
      const active = current.tasks.find(t => t.claimed);
      if (active) message($("#previewStatus"), "Running · " + active.phase.replaceAll("-", " "));
    } catch { /* The original request reports any failure. */ }
  }, 2500);
  try {
    const result = publishing ? await api(mode, {issue, files, publish, confirm: true}) :
      await api("preview", {task: $("#task").value, files, confirm: true});
    showResult(result);
  } catch (error) {
    message($("#previewStatus"), errorText(error), "error");
  } finally {
    clearInterval(timer);
    running = false;
    $("#closePreview").disabled = false;
    await update("status");
    runControls();
  }
};

for (const role of roles) {
  const row = node("div", "", "role");
  for (const type of ["model", "reasoning"]) {
    const label = node("label", role[0].toUpperCase() + role.slice(1) + " " + type);
    const input = document.createElement("select");
    input.name = role + "_" + type;
    input.required = true;
    if (type === "model") {
      input.onchange = () => updateEfforts(role, field(role + "_reasoning").value);
    }
    label.append(input);
    row.append(label);
  }
  $("#roles").append(row);
}

function choices(select, items, current, placeholder) {
  const prompt = new Option(placeholder, "");
  prompt.disabled = true;
  select.replaceChildren(prompt, ...items.map(value => new Option(value, value)));
  if (current && !items.includes(current)) {
    if (!catalog.length) select.add(new Option(current, current));
    else prompt.textContent = current + " unavailable · choose again";
  }
  select.value = items.includes(current) || !catalog.length ? current : "";
}

function updateEfforts(role, effort) {
  const model = field(role + "_model").value;
  const efforts = catalog.find(m => m.id === model)?.efforts || [];
  choices(field(role + "_reasoning"), efforts, effort, model ? "Select reasoning" : "Choose a model first");
}

function updateChoices(reset = false) {
  for (const role of roles) {
    const saved = state.settings?.agents[role];
    const model = field(role + "_model");
    const current = reset ? saved?.model || "" : model.value;
    const effort = reset ? saved?.reasoning || "" : field(role + "_reasoning").value;
    choices(model, catalog.map(m => m.id), current, catalog.length ? "Select model" : "Load models first");
    updateEfforts(role, effort);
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
    field("readyPolicy").value = cfg.github.ready_policy;
    field("requestReviews").checked = cfg.github.request_reviews;
    field("autoAccept").checked = cfg.github.allow_auto_accept;
    field("protection").value = cfg.github.protection;
    field("makers").value = cfg.github.decision_makers.join(", ");
    field("reviewers").value = cfg.github.authorized_reviewers.join(", ");
    field("reserve").value = cfg.budget.reserve_percent;
    field("buffer").value = cfg.budget.safety_buffer_percent;
    field("workers").value = cfg.execution.max_parallel_workers;
    field("poll").value = cfg.execution.poll_seconds;
    field("generate").checked = cfg.validation.generate_tests;
    field("execute").checked = cfg.validation.run_tests;
  }
  showAuth();
  reviewerSettings();
  updateChoices(true);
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
    ready_policy: read("readyPolicy"),
    request_reviews: field("requestReviews").checked,
    allow_auto_accept: read("auth") === "app" && field("autoAccept").checked,
    protection: read("protection"),
    decision_makers: read("makers").split(",").map(s => s.trim()).filter(Boolean),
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
    execution: {max_parallel_workers: Number(read("workers")), poll_seconds: Number(read("poll"))},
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
      message($("#catalogMessage"), note + ". Choose a model and reasoning level for each role.", "success");
      const warning = result.unsupported.length ? " · Check settings for " + result.unsupported.join(", ") : "";
      message(target, "Signed in · " + note + warning, warning ? "error" : "success");
    } else if (action === "git") {
      message(target, "Clean checkout · " + result.base_sha.slice(0, 9), "success");
    } else {
      const approvals = result.required_approvals === null ? "Approval rules unknown" :
        result.required_approvals + (result.required_approvals === 1 ? " approval required" : " approvals required");
      const missing = result.app?.missing_write_permissions || [];
      const flags = [result.bot, result.visibility, result.protected ? "Protected" : "Unprotected", approvals,
        result.protection === "application" ? "Application safeguards" : "Native rules required",
        result.issues_enabled ? "Issues enabled" : "Issues disabled"];
      if (result.app) {
        flags.push(missing.length ? "Missing write access to " + missing.join(", ") :
          "App grants confirmed");
      }
      for (const [login, role] of Object.entries(result.reviewer_roles || {})) {
        flags.push(login + " (" + role + ")");
      }
      flags.push("Read-only check");
      message(target, flags.filter(Boolean).join(" · "));
    }
  } catch (error) {
    if (state?.revision !== revision) return;
    message(target, errorText(error), "error");
    if (action === "codex") {
      idleQuota("Check failed");
      message($("#catalogMessage"), errorText(error), "error");
    }
  } finally { buttons.forEach(b => b.disabled = action !== "codex" && !state?.settings); }
}

document.querySelectorAll("[data-check]").forEach(b => b.onclick = () => check(b.dataset.check));
idleQuota();
update("status");
