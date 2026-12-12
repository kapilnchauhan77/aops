"use strict";

const byId = id => document.getElementById(id);
const choices = document.querySelectorAll("button[data-key]");
const scenarios = {
  quota: {
    title: "Switch accounts automatically",
    explanation: "Alpha hit its quota after editing a file. With --task-key parser, aops passed the changed path and Alpha’s note to Beta in the same run.",
    reason: "Quota reached",
    action: "Switch login"
  },
  auth: {
    title: "Continue without a task key",
    explanation: "Alpha’s login expired. Beta received the note during the same run. Without a task key, aops skipped the Git path check and kept no checkpoint for later.",
    reason: "Login expired",
    action: "Switch login"
  },
  timeout: {
    title: "Resume a stopped task",
    explanation: "Alpha timed out with fallback disabled. A second run used --resume with the same key and brief. In real work, check the edits before resuming.",
    reason: "Timed out",
    action: "Manual restart"
  }
};

function displayTime(value) {
  if (!value) return "Time unknown";
  return new Date(value).toISOString().replace("T", " ").replace("Z", " UTC");
}

function render(data) {
  const key = location.hash.slice(1);
  const selected = Object.hasOwn(scenarios, key) ? key : "quota";
  const info = scenarios[selected];
  const result = data[selected];
  const [first, last] = result.attempts;
  choices.forEach(button => button.setAttribute("aria-pressed", button.dataset.key === selected));
  byId("title").textContent = info.title;
  byId("explanation").textContent = info.explanation;
  const count = result.runs === 1 ? "1 run" : result.runs + " runs";
  byId("receipt").textContent = count + "  /  Task key " + (result.task_key || "none");
  byId("first").textContent = first.account;
  byId("last").textContent = last.account;
  byId("stop").textContent = info.reason;
  byId("action").textContent = info.action;
  byId("received").textContent = "What " + last.account[0].toUpperCase() + last.account.slice(1) + " received";
  byId("brief").textContent = result.brief;
  byId("note").textContent = result.checkpoint.note.replace(" token=", "\ntoken=");
  byId("note-time").textContent = displayTime(result.checkpoint.note_updated_at);
  byId("attempt-time").textContent = displayTime(result.checkpoint.history?.at(-1)?.recorded_at);
  byId("files").textContent = result.checkpoint.files?.join(", ") || "No paths recorded";
  byId("raw").textContent = JSON.stringify({brief: result.brief, checkpoint: result.checkpoint}, null, 2);
}

async function loadDemo() {
  byId("notice").hidden = false;
  try {
    const response = await fetch("./handoffs.json");
    if (!response.ok) throw new Error("No data");
    const data = await response.json();
    render(data);
    window.addEventListener("hashchange", () => render(data));
    choices.forEach(button => button.addEventListener("click", () => {
      location.hash = button.dataset.key;
    }));
    byId("toggle").addEventListener("click", () => {
      const showJson = byId("raw").hidden;
      byId("summary").hidden = showJson;
      byId("raw").hidden = !showJson;
      byId("toggle").setAttribute("aria-pressed", showJson);
    });
    byId("demo").hidden = false;
    byId("notice").hidden = true;
  } catch {
    byId("notice").textContent = "Couldn’t load the recordings. Run the example below to see the handoffs.";
  }
}

byId("copy").addEventListener("click", async () => {
  const button = byId("copy");
  try {
    await navigator.clipboard.writeText(byId("command").textContent);
    button.textContent = "Copied";
  } catch {
    const range = document.createRange();
    range.selectNodeContents(byId("command"));
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    button.textContent = "Copy selection manually";
  }
  window.setTimeout(() => { button.textContent = "Copy"; }, 2500);
});

loadDemo();
