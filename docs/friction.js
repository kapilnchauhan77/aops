"use strict";

const el = id => document.getElementById(id);
const book = "https://github.com/kapilnchauhan77/aops#";
const mobile = window.matchMedia("(max-width: 840px)");
const initial = el("initial");
const exportNotice = el("notice").textContent;
const perPage = 6;
const number = new Intl.NumberFormat("en-US");
const dollars = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const help = new Map([
  ["timeout", ["Timeout", "Check the latest checkpoint and files before restarting. A worker might have finished part of the task or already taken an external action.", "Resume from a checkpoint", "resume-after-an-account-switch"]],
  ["timeout_with_output", ["Timeout with output", "Captured text does not establish completion. Check files, checkpoints and external actions before rerunning.", "Resume from a checkpoint", "resume-after-an-account-switch"]],
  ["invalid_verdict", ["Invalid verdict", "Look for a second verdict or a build reminder in the review. If you use Claude Code, ask it for a structured decision.", "Check the review format", "get-a-structured-verdict-from-claude-code"]],
  ["auth", ["Login failed", "Sign in again through the affected CLI. Check that the active profile matches the account you meant to use.", "Check the account setup", "configure-accounts"]],
  ["quota", ["Quota reached", "Check when the provider resets its limit. If another eligible worker continued, verify its result before starting the job again.", "Check the fallback route", "configure-accounts"]],
  ["empty_reply", ["Empty reply", "Try the CLI with a short test prompt and check where it writes its answer. Review any saved progress before retrying.", "Troubleshoot a stopped task", "when-a-run-stops"]],
  ["interrupted", ["Interrupted", "Look for the last saved note and any changes on disk. Check which steps are still outstanding before you resume.", "Review saved progress", "resume-after-an-account-switch"]],
  ["cannot", ["Worker could not finish", "Check which input or permission the worker lacked. If it needed a file, include the relevant material in the next brief.", "Review the task brief", "run-a-task"]],
  ["model_error", ["Model error", "Check that the configured model is available to the selected account.", "Check your configuration", "configure-accounts"]]
]);

const retry = { snaps: null, selected: null, task: "", copyRequest: 0 };
let exportCopyRequest = 0;
let fileRequest = 0;

let rows = [];
let ranked = [];
let selected;
let page = 0;
let buttons;

function duration(seconds) {
  if (seconds > 0 && seconds < 1) return "<1s";
  const total = Math.round(seconds);
  const units = [[Math.floor(total / 3600), "h"], [Math.floor(total % 3600 / 60), "m"], [total % 60, "s"]];
  return units.filter(([value]) => value).map(([value, unit]) => number.format(value) + unit).join(" ") || "0s";
}

function amount(value) {
  if (value === null) return "Unknown";
  return value > 0 && value < 0.01 ? "<$0.01" : dollars.format(value);
}

function count(value, word) {
  return number.format(value) + " " + word + (value === 1 ? "" : "s");
}

function advice(row) {
  return help.get(row.issue) || [row.issue === "error" ? "Operator error" : row.issue,
    "Inspect the failed attempt in your local CLI. Check the worker's output and any saved progress before retrying.",
    "Troubleshoot a stopped task", "when-a-run-stops"];
}

function placeDetail() {
  const panel = el("detail");
  if (!selected) return;
  if (mobile.matches) buttons.get(selected).after(panel);
  else el("report").append(panel);
}

function select(row, expand = true) {
  selected = row;
  const narrow = mobile.matches;
  el("detail").hidden = narrow && !expand;
  for (const [item, button] of buttons) {
    button.removeAttribute(narrow ? "aria-pressed" : "aria-expanded");
    button.setAttribute(narrow ? "aria-expanded" : "aria-pressed", String(row === item && !el("detail").hidden));
  }
  const [reason, tip, label, target] = advice(row);
  el("reason").textContent = reason;
  el("task").textContent = row.operator + " / " + row.task_type;
  el("elapsed").textContent = duration(row.attempt_seconds);
  el("count").textContent = number.format(row.attempts);
  el("later").textContent = row.runs ? row.runs_with_later_ok + " of " + row.runs : "No run IDs";
  el("price").textContent = amount(row.reported_list_cost_usd) +
    (row.reported_list_cost_usd !== null && row.total_list_cost_usd === null ? " partial" : "");
  const priced = row.list_cost_reported_attempts;
  const receipts = priced === 0 ? "No prices reported." : row.attempts === 1 ? "One price reported." :
    priced + " of " + count(row.attempts, "attempt") + " reported a price.";
  el("coverage").textContent = receipts +
    (row.total_list_cost_usd === null ? " The full cost is unknown." : " Your bill may differ.");
  el("tip").textContent = tip;
  el("guide").textContent = label;
  el("guide").href = book + target;
  placeDetail();
}

function metric(row) {
  if (el("order").value === "price") {
    const cost = row.reported_list_cost_usd;
    return [cost, amount(cost), cost !== null && row.total_list_cost_usd === null ? "Partial" : ""];
  }
  if (el("order").value === "open") {
    const open = row.runs - row.runs_with_later_ok;
    return row.runs ? [open, count(open, "run"), "of " + row.runs] : [null, "No run IDs", ""];
  }
  return [row.attempt_seconds, duration(row.attempt_seconds), ""];
}

function add(parent, tag, text, className) {
  const item = document.createElement(tag);
  item.textContent = text;
  if (className) item.className = className;
  parent.append(item);
  return item;
}

function drawPage() {
  const start = page * perPage;
  const slice = ranked.slice(start, start + perPage);
  const max = metric(ranked[0])[0] || 1;
  el("report").append(el("detail"));
  el("groups").replaceChildren();
  buttons = new Map();
  for (const row of slice) {
    const [raw, display, extra] = metric(row);
    const button = add(el("groups"), "button", "", "row");
    button.type = "button";
    button.setAttribute("aria-controls", "detail");
    const name = add(button, "span", advice(row)[0], "name");
    add(name, "small", row.operator + " / " + row.task_type);
    const scale = add(button, raw === null ? "span" : "progress", "", "track");
    scale.setAttribute("aria-hidden", "true");
    if (raw !== null) {
      scale.max = max;
      scale.value = raw;
    }
    const value = add(button, "span", display, "value");
    if (extra) add(value, "small", extra);
    buttons.set(row, button);
    button.addEventListener("click", () => {
      const oldTop = button.getBoundingClientRect().top;
      select(row, selected !== row || el("detail").hidden);
      // When a panel above this row collapses, keep the tapped row in view.
      if (mobile.matches && button.getBoundingClientRect().top < 0 && oldTop >= 0) {
        button.scrollIntoView({block: "start"});
      }
    });
  }
  el("pages").hidden = ranked.length <= perPage;
  el("previous").disabled = page === 0;
  el("next").disabled = start + perPage >= ranked.length;
  el("range").textContent = (start + 1) + "–" + (start + slice.length) + " of " + ranked.length;
  select(slice[0], !mobile.matches);
}

function refresh() {
  const operator = el("operator").value;
  const filtered = operator ? rows.filter(row => row.operator === operator) : rows;
  const totals = el("totals");
  totals.replaceChildren();
  page = 0;
  el("controls").hidden = el("report").hidden = el("limits").hidden = filtered.length === 0;
  if (!filtered.length) {
    selected = null;
    el("report").append(el("detail"));
    el("groups").replaceChildren();
    for (const id of ["reason", "task", "elapsed", "count", "later", "price", "coverage", "tip", "guide"]) {
      el(id).textContent = "";
    }
    el("guide").removeAttribute("href");
    buttons = ranked = null;
    totals.textContent = "No failed attempts in this report. Try a longer date range if you expected failures.";
    return;
  }
  const { seconds, attempts, priced, reported, total } = frictionData.summarize(filtered);
  const time = add(totals, "span", "");
  add(time, "strong", duration(seconds));
  time.append(" across " + count(attempts, "failed attempt"));
  const cost = reported === null ? "List cost unknown" : amount(reported) + (total === null ? " subtotal" : " list cost");
  add(totals, "span", cost + " · " + priced + " of " + attempts + " priced");
  ranked = frictionData.rank(filtered, el("order").value);
  drawPage();
}

const emptyStat = { runs: 0, affected: 0, ok: 0, seconds: 0 };
const isWhole = value => Number.isSafeInteger(value) && value >= 0;

function readSnapshot(raw) {
  if (!raw || typeof raw !== "object" || !Array.isArray(raw.groups)) return null;
  const seconds = raw.retry_budget_seconds;
  const excluded = raw.excluded_runs ?? 0;
  if (!isWhole(seconds) || seconds % 60 || !isWhole(excluded)) return null;
  const tasks = new Map([["", { ...emptyStat }]]);
  for (const group of raw.groups) {
    if (!group || typeof group.task_type !== "string" || !group.task_type.trim()) return null;
    const { runs, affected_runs: affected, later_ok_runs: ok, later_failed_seconds: time } = group;
    if (![runs, affected, ok].every(isWhole) || affected > runs || ok > affected) return null;
    if (!Number.isFinite(time) || time < 0) return null;
    for (const key of ["", group.task_type]) {
      if (!tasks.has(key)) tasks.set(key, { ...emptyStat });
      const stat = tasks.get(key);
      stat.runs += runs;
      stat.affected += affected;
      stat.ok += ok;
      stat.seconds = Math.round((stat.seconds + time) * 10) / 10;
    }
  }
  for (const stat of tasks.values()) {
    if (!Object.values(stat).every(Number.isFinite)) return null;
  }
  return { seconds, excluded, tasks };
}

// Returns snapshots sorted by limit, or null when the data is absent or has no valid snapshot.
function readReplays() {
  const node = el("replays");
  if (!node) return null;
  let data;
  try {
    data = JSON.parse(node.textContent);
  } catch {
    return null;
  }
  if (!Array.isArray(data)) return null;
  const snaps = data.map(readSnapshot).filter(Boolean).sort((a, b) => a.seconds - b.seconds);
  const unique = snaps.filter((snap, index) => index === 0 || snap.seconds !== snaps[index - 1].seconds);
  return unique.length ? unique : null;
}

const limitText = seconds => seconds / 60 + "m";
const retryStat = snap => snap.tasks.get(retry.task) || emptyStat;

function clearRetryNotice() {
  el("retry-notice").textContent = "";
  return ++retry.copyRequest;
}

function summarizeRetry() {
  const snap = retry.selected;
  const stat = retryStat(snap);
  const summary = el("retry-summary");
  clearRetryNotice();
  const limit = limitText(snap.seconds);
  if (!stat.runs) {
    summary.textContent = retry.task ? "No runs to replay for this task." : "No runs to replay.";
  } else if (!stat.affected) {
    summary.textContent = "At " + limit + ", " + (stat.runs === 1 ? "this run would keep all its attempts." :
      "0 of " + count(stat.runs, "run") + " would stop earlier.");
  } else {
    const which = stat.runs === 1 ? "this run" : number.format(stat.affected) + " of " + count(stat.runs, "run");
    const replies = stat.ok ? number.format(stat.ok) + (stat.ok === 1 ? " reply" : " replies") +
      " would be skipped." : "No later reply was recorded.";
    summary.textContent = "At " + limit + ", " + which + " would stop earlier. " + replies;
  }
  el("retry-command").textContent = "aops usage --days " + retry.days + " --retry-budget " + limit;
}

function showRetryExclusions() {
  const exclusions = el("retry-exclusions");
  const withExclusions = retry.snaps.filter(snap => snap.excluded > 0);
  if (!withExclusions.length) return;

  const first = withExclusions[0].excluded;
  const sameAtEveryLimit = retry.snaps.every(snap => snap.excluded === first);
  const totals = sameAtEveryLimit ? count(first, "run") :
    withExclusions.map(snap => count(snap.excluded, "run") + " at " + limitText(snap.seconds)).join(", ");
  exclusions.textContent = "Across all tasks and operators, the replay excludes " + totals + ".";
  exclusions.hidden = false;
}

function drawRetry() {
  const stats = retry.snaps.map(retryStat);
  const peak = Math.max(...stats.map(stat => stat.seconds));
  const body = el("retry-rows");
  body.replaceChildren();
  retry.snaps.forEach((snap, index) => {
    const stat = stats[index];
    const row = add(body, "tr", "");
    const head = add(row, "th", "");
    head.scope = "row";
    const label = add(head, "label", "");
    const radio = document.createElement("input");
    radio.type = "radio";
    radio.name = "retry-limit";
    radio.value = String(index);
    radio.checked = snap === retry.selected;
    label.append(radio);
    add(label, "span", limitText(snap.seconds));
    if (!stat.runs) {
      add(row, "td", "No runs to compare").colSpan = 2;
      return;
    }
    const wrap = add(add(row, "td", ""), "div", "", "skipcell");
    add(wrap, "span", duration(stat.seconds));
    const bar = add(wrap, "progress", "");
    bar.setAttribute("aria-hidden", "true");
    bar.max = peak > 0 ? peak : 1;
    bar.value = stat.seconds;
    add(row, "td", number.format(stat.ok));
  });
  summarizeRetry();
}

function loadRetry(snaps, days, source) {
  retry.snaps = snaps;
  retry.days = days;
  retry.task = "";
  retry.selected = null;
  el("retry-task").replaceChildren();
  el("retry-rows").replaceChildren();
  for (const id of ["retry-summary", "retry-exclusions", "retry-command", "retry-source", "retry-period"]) {
    el(id).textContent = "";
  }
  el("retry-exclusions").hidden = true;
  clearRetryNotice();
  const available = snaps?.some(snap => snap.excluded || snap.tasks.get("").runs);
  el("retry").hidden = el("retry-jump").hidden = !available;
  if (!available) return;

  const names = new Set();
  for (const snap of snaps) for (const name of snap.tasks.keys()) if (name) names.add(name);
  el("retry-task").add(new Option("All tasks", ""));
  for (const name of [...names].sort()) el("retry-task").add(new Option(name, name));
  el("retry-source").textContent = source + ".";
  el("retry-period").textContent = "Replay the last " + count(days, "day");
  retry.selected = snaps.find(snap => snap.seconds === 2400) || snaps[0];
  showRetryExclusions();
  drawRetry();
}

function loadReport({ groups, snaps, days }, isInitial) {
  rows = groups;
  el("problem").textContent = "";
  const source = isInitial ? (initial.dataset.label || "Sample data") : "Local report";
  el("source").textContent = source;
  el("reset").hidden = isInitial;
  el("reset").textContent = initial.dataset.label ? "Use snapshot" : "Use sample";
  el("operator").replaceChildren(new Option("All", ""));
  for (const name of [...new Set(rows.map(row => row.operator))].sort()) {
    el("operator").add(new Option(name, name));
  }
  el("order").value = "time";
  ++exportCopyRequest;
  el("notice").textContent = exportNotice;
  refresh();
  const retrySource = isInitial ? (initial.dataset.label || "48 hours of sample data") : source;
  loadRetry(snaps, days, retrySource);
}

function changePage(direction) {
  page += direction;
  drawPage();
  const button = buttons.get(selected);
  button.focus({ preventScroll: true });
  button.scrollIntoView({ block: "nearest" });
}

el("previous").addEventListener("click", () => changePage(-1));
el("next").addEventListener("click", () => changePage(1));
el("operator").addEventListener("change", refresh);
el("order").addEventListener("change", refresh);
mobile.addEventListener("change", () => {
  if (selected) select(selected, !mobile.matches);
});
const sample = { groups: frictionData.parse(initial.textContent), snaps: readReplays(), days: 2 };
el("reset").addEventListener("click", () => {
  loadReport(sample, true);
  el("open").focus();
});
el("open").addEventListener("click", () => el("file").click());
el("file").addEventListener("change", async () => {
  const file = el("file").files[0];
  if (!file) return;
  const request = ++fileRequest;
  el("file").value = "";
  el("open").disabled = el("reset").disabled = true;
  el("open").textContent = "Reading…";
  try {
    if (file.size > frictionData.MAX_BYTES) {
      el("problem").textContent = "This file exceeds 2 MiB. Export a shorter period and try again. The previous report is still open.";
      return;
    }
    const text = await file.text();
    if (request !== fileRequest) return;
    const report = frictionData.parseReport(text);
    const view = Array.isArray(report) ? { groups: report, snaps: null, days: null } :
      { groups: report.groups, snaps: report.replays.map(readSnapshot), days: report.days };
    loadReport(view, false);
  } catch (error) {
    if (request !== fileRequest) return;
    const reason = error instanceof frictionData.FrictionDataError ? error.message : "Could not read this file.";
    el("problem").textContent = reason + " Check the export instructions. The previous report is still open.";
  } finally {
    if (request === fileRequest) {
      el("open").textContent = "Open report";
      el("open").disabled = el("reset").disabled = false;
      el("open").focus();
    }
  }
});
el("retry-task").addEventListener("change", () => {
  retry.task = el("retry-task").value;
  drawRetry();
});
el("retry-rows").addEventListener("change", event => {
  if (event.target.type !== "radio") return;
  retry.selected = retry.snaps[Number(event.target.value)];
  summarizeRetry();
});
el("retry-copy").addEventListener("click", async () => {
  const request = clearRetryNotice();
  const command = el("retry-command").textContent;
  let message = "Command copied.";
  try {
    await navigator.clipboard.writeText(command);
  } catch {
    message = "Could not copy. Select the command above and copy it with your keyboard.";
  }
  if (request === retry.copyRequest) el("retry-notice").textContent = message;
});
el("copy").addEventListener("click", async () => {
  const request = ++exportCopyRequest;
  let message = "Command copied. Run it in the directory where you want to save the file.";
  try {
    await navigator.clipboard.writeText(el("command").textContent);
  } catch {
    message = "Select the command above and copy it with your keyboard.";
  }
  if (request === exportCopyRequest) el("notice").textContent = message;
});
loadReport(sample, true);
el("app").hidden = false;
// The page grew above these sections after the browser placed the fragment.
const anchor = new Map([["#retry", "retry"], ["#export", "export"]]).get(location.hash);
if (anchor && !el(anchor).hidden) el(anchor).scrollIntoView();
