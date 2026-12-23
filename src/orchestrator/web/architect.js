"use strict";

let chatData;
let chatBusy = false;
const lines = text => text.split(/\r?\n/).map(s => s.trim()).filter(Boolean);

function drawConversation() {
  const log = $("#chatLog");
  log.replaceChildren();
  $("#chatFiles").value = chatData.files.join("\n");
  $("#contextDetails").open = !!chatData.files.length;
  if (!chatData.messages.length) {
    const intro = node("div", "", "starter");
    intro.append(node("h3", "What would you like to build?"),
      node("p", "Try a starting point or write your own message."));
    for (const prompt of [
      "Suggest three directions for a new feature and compare the tradeoffs.",
      "Help me design a new enemy. Ask me about its behavior and stats before deciding.",
      "Break this idea into milestones and identify missing decisions."
    ]) {
      const button = node("button", prompt);
      button.onclick = () => { $("#chatMessage").value = prompt; $("#chatMessage").focus(); };
      intro.append(button);
    }
    log.append(intro);
  }
  for (const entry of chatData.messages) {
    const human = entry.role === "human";
    const turn = node("article", "", human ? "turn human" : "turn");
    turn.append(node("strong", human ? "You" : "Architect"), node("div", entry.text));
    log.append(turn);
  }
  log.scrollTop = log.scrollHeight;
  drawDrafts();
}

function drawDrafts() {
  const proposal = chatData.proposal;
  const list = $("#draftList");
  const count = proposal?.tasks.length || 0;
  $("#draftCount").textContent = count + (count === 1 ? " draft" : " drafts");
  list.replaceChildren();
  const repo = state.settings.github;
  $("#publishDrafts").hidden = !proposal || chatData.complete || repo.authentication !== "app";
  $("#publishDrafts").textContent = chatData.publishing ? "Retry publication" : "Publish issues to GitHub";
  message($("#publishHint"), "");
  if (!proposal) {
    list.append(node("p", "Generate drafts from your conversation to review the scope, dependencies and open questions here.", "emptyDrafts"));
    return;
  }
  list.append(node("p", proposal.summary));
  for (const [index, task] of proposal.tasks.entries()) {
    const card = node("article", "", "draftCard");
    const needsInput = task.questions.length > 0;
    const label = needsInput ? "ai:needs-input" : "ai:backlog";
    const heading = node("div", "", "row");
    heading.append(node("strong", (index + 1) + ". " + task.title),
      node("span", label, needsInput ? "badge unanswered" : "badge"));
    card.append(heading, node("p", task.objective));
    if (task.dependencies.length) card.append(node("p", "Depends on drafts " + task.dependencies.join(", ")));
    if (needsInput) {
      const questions = node("ol", "", "questions");
      for (const q of task.questions) questions.append(node("li", q));
      card.append(questions);
    }
    const detail = node("details", "");
    detail.append(node("summary", "Full specification"));
    for (const [key, name] of Object.entries({scope:"Scope", non_goals:"Non-goals", context:"Context",
      constraints:"Constraints", acceptance:"Acceptance criteria", deliverables:"Deliverables",
      complexity:"Complexity", validation:"Validation"})) {
      detail.append(node("strong", name), node("p", task[key]));
    }
    const paths = node("label", "Editable paths · one per line");
    const input = node("textarea", "");
    input.rows = 2;
    input.value = task.paths.join("\n");
    input.placeholder = "Enter the approved paths before publishing";
    input.readOnly = !!(chatData.publishing || chatData.complete);
    paths.append(input);
    card.append(detail, paths);
    if (repo.allow_auto_accept || chatData.policies?.[index] === "auto") {
      const policy = node("label", "Merge policy");
      const select = node("select", "");
      select.append(new Option("Human approval by default", "default"),
        new Option("Require human approval", "human"),
        new Option("Auto-merge after AI review", "auto"));
      select.value = chatData.policies?.[index] || "default";
      select.disabled = !!(chatData.publishing || chatData.complete);
      policy.append(select);
      card.append(policy);
      if (!chatData.complete && task.merge_preference === "auto")
        card.append(node("p", "Architect suggests automatic merge. Select it above to authorize it."));
    }
    const id = chatData.published[index + 1];
    if (id) {
      const link = node("a", "View issue #" + id);
      link.href = "https://github.com/" + repo.owner + "/" + repo.name + "/issues/" + id;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      card.append(link);
    }
    list.append(card);
  }
  if (chatData.complete) message($("#publishHint"), "Published. Review each issue on GitHub.", "success");
  else if (repo.authentication !== "app") message($("#publishHint"), "Configure a GitHub App to publish.");
}

function chatControls() {
  const disabled = chatBusy || !chatData;
  $("#newChat").disabled = disabled;
  $("#sendChat").disabled = $("#chatMessage").disabled = $("#chatFiles").disabled =
    disabled || !!chatData?.publishing || !!state?.paused;
  $("#draftIssues").disabled = $("#sendChat").disabled || !chatData?.messages.length;
  $("#publishDrafts").disabled = disabled || !!state?.paused;
  for (const input of document.querySelectorAll("#draftList textarea")) input.disabled = disabled;
}

async function chatAction(action, data = {}) {
  if (chatBusy) return;
  const status = action === "publish" ? $("#publishHint") : $("#chatStatus");
  chatBusy = true;
  chatControls();
  message(status, {history:"Loading…", send:"Architect is thinking…", draft:"Preparing issue drafts…",
    clear:"Starting a new conversation…", publish:"Creating GitHub issues…"}[action]);
  try {
    chatData = await api("architect-" + action, {version: chatData?.version,
      confirm: action !== "history", files: lines($("#chatFiles").value), ...data});
    if (action === "send" || action === "clear") $("#chatMessage").value = "";
    message(status, "");
    drawConversation();
    if (action === "publish") await update("status");
    if (state.paused) message($("#chatStatus"), "Resume the project from Overview to continue.");
  } catch (error) {
    if (action === "publish") {
      try { chatData = await api("architect-history"); drawConversation(); } catch { /* Keep the preview. */ }
    }
    message(status, errorText(error), "error");
  } finally { chatBusy = false; chatControls(); }
}

$("#architectTab").onclick = () => {
  view(false, true);
  if ($("#architect").hidden) return;
  const agent = state.settings.agents.architect;
  $("#architectModel").textContent = agent.model + " · " + agent.reasoning;
  chatAction("history");
};
$("#newChat").onclick = () => {
  if (confirm("Clear this local conversation and its draft preview? Published GitHub issues will remain.")) chatAction("clear");
};
$("#chatForm").onsubmit = event => {
  event.preventDefault();
  const text = $("#chatMessage").value.trim();
  if (text) chatAction("send", {message: text});
};
$("#chatMessage").onkeydown = event => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) $("#chatForm").requestSubmit();
};
$("#draftIssues").onclick = () => {
  if ($("#chatMessage").value.trim()) return message($("#chatStatus"), "Send your unsent message or clear it first.");
  chatAction("draft");
};
$("#publishDrafts").onclick = () => {
  const paths = Array.from(document.querySelectorAll("#draftList textarea"), t => lines(t.value));
  if (paths.some(p => !p.length)) return message($("#publishHint"), "Provide editable paths for every issue.", "error");
  const repo = state.settings.github;
  const publish = repo.owner + "/" + repo.name;
  const policies = Array.from(document.querySelectorAll(".draftCard"), card =>
    card.querySelector("select")?.value || "default");
  const auto = policies.flatMap((p, i) => p === "auto" ? [i + 1] : []);
  const warning = auto.length ? "\nAutomatic merge WITHOUT human PR approval for drafts " + auto.join(", ") + "." : "";
  if (confirm("Publish these " + paths.length + " drafts and their file scopes to " + publish +
      "? No developer will start until a human applies ai:ready and requirements are complete." + warning)) {
    chatAction("publish", {publish, paths, policies});
  }
};
