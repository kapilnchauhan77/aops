"use strict";

const el = id => document.getElementById(id);
const book = "https://github.com/kapilnchauhan77/aops#";
const mobile = window.matchMedia("(max-width: 840px)");
const initial = el("initial");
const perPage = 6;
const number = new Intl.NumberFormat("en-US");
const dollars = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const help = new Map([
  ["timeout", ["Timeout", "Check the latest checkpoint and files before restarting. A worker might have finished part of the task or already taken an external action.", "Resume from a checkpoint", "resume-after-an-account-switch"]],
  ["invalid_verdict", ["Invalid verdict", "Look for a second verdict or a build reminder in the review. If you use Claude Code, ask it for a structured decision.", "Check the review format", "get-a-structured-verdict-from-claude-code"]],
  ["auth", ["Login failed", "Sign in again through the affected CLI. Check that the active profile matches the account you meant to use.", "Check the account setup", "configure-accounts"]],
  ["quota", ["Quota reached", "Check when the provider resets its limit. If another eligible worker continued, verify its result before starting the job again.", "Check the fallback route", "configure-accounts"]],
  ["empty_reply", ["Empty reply", "Try the CLI with a short test prompt and check where it writes its answer. Review any saved progress before retrying.", "Troubleshoot a stopped task", "when-a-run-stops"]],
  ["interrupted", ["Interrupted", "Look for the last saved note and any changes on disk. Check which steps are still outstanding before you resume.", "Review saved progress", "resume-after-an-account-switch"]],
  ["cannot", ["Worker could not finish", "Check which input or permission the worker lacked. If it needed a file, include the relevant material in the next brief.", "Review the task brief", "run-a-task"]],
  ["model_error", ["Model error", "Check that the configured model is available to the selected account.", "Check your configuration", "configure-accounts"]]
]);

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
  el("controls").hidden = el("report").hidden = el("limits").hidden = filtered.length === 0;
  if (!filtered.length) {
    selected = null;
    el("report").append(el("detail"));
    el("groups").replaceChildren();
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
  page = 0;
  drawPage();
}

function loadReport(data, isInitial) {
  rows = data;
  el("problem").textContent = "";
  el("source").textContent = isInitial ? (initial.dataset.label || "Sample data") : "Local report";
  el("reset").hidden = isInitial;
  el("reset").textContent = initial.dataset.label ? "Use snapshot" : "Use sample";
  el("operator").replaceChildren(new Option("All", ""));
  for (const name of [...new Set(rows.map(row => row.operator))].sort()) {
    el("operator").add(new Option(name, name));
  }
  el("order").value = "time";
  refresh();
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
el("reset").addEventListener("click", () => {
  loadReport(frictionData.parse(initial.textContent), true);
  el("open").focus();
});
el("open").addEventListener("click", () => el("file").click());
el("file").addEventListener("change", async () => {
  const file = el("file").files[0];
  if (!file) return;
  el("file").value = "";
  el("open").disabled = el("reset").disabled = true;
  el("open").textContent = "Reading…";
  try {
    if (file.size > 2097152) {
      el("problem").textContent = "This file exceeds 2 MiB. Export a shorter period and try again.";
      return;
    }
    loadReport(frictionData.parse(await file.text()), false);
  } catch {
    el("problem").textContent = "Could not read this summary. Run the export command below with aops 0.6.0 or later. The previous report is still open.";
  } finally {
    el("open").textContent = "Open report";
    el("open").disabled = el("reset").disabled = false;
    el("open").focus();
  }
});
el("copy").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(el("command").textContent);
    el("notice").textContent = "Command copied. Run it in the directory where you want to save the file.";
  } catch {
    el("notice").textContent = "Select the command above and copy it with your keyboard.";
  }
});
loadReport(frictionData.parse(initial.textContent), true);
el("app").hidden = false;
