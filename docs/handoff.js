"use strict";

const byId = id => document.getElementById(id);
const key = byId("key");
const fields = { task: "Goal", failure: "Failed check", decision: "Decision", next: "Next check" };
const inputs = [key, ...Object.keys(fields).map(byId)];
const preview = byId("preview");
const statusLine = byId("status");
const copy = byId("copy-note");
const download = byId("download");
const clear = byId("clear");
let previous;

function render() {
  const name = key.value;
  const validKey = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/.test(name);
  key.setAttribute("aria-invalid", String(!validKey));
  preview.replaceChildren();
  for (const [id, title] of Object.entries(fields)) {
    const text = byId(id).value.trim();
    if (!text) continue;
    const heading = document.createElement("strong");
    heading.textContent = title;
    if (preview.childNodes.length) preview.append("\n\n");
    preview.append(heading, "\n", text);
  }
  const bytes = new TextEncoder().encode(preview.textContent).length;
  byId("count").textContent = `${bytes} / 4096 bytes`;
  const error = !validKey ? "Start the key with a letter or number. Use letters A–Z, digits, dots, underscores or hyphens."
    : !bytes ? "Add at least one task detail."
    : bytes > 4096 ? "Shorten your note to 4096 UTF-8 bytes or fewer."
    : preview.textContent.includes("\0") ? "Remove null characters from the note." : "";
  statusLine.textContent = error;
  download.disabled = copy.disabled = Boolean(error);
  byId("commands").textContent = error ? "Complete the note to see the checkpoint commands."
    : `aops checkpoint save ${name} --file "$HOME/Downloads/${name}.txt"\naops checkpoint show ${name}\ngit status --short`;
}

for (const input of inputs) input.addEventListener("input", render);
clear.addEventListener("click", () => {
  const snapshot = inputs.map(input => input.value);
  inputs.forEach((input, i) => { input.value = previous ? previous[i] : ""; });
  clear.textContent = previous ? "Swap notes" : "Restore note";
  previous = snapshot;
  render();
  key.focus();
});
copy.addEventListener("click", async () => {
  const note = preview.textContent;
  try {
    await navigator.clipboard.writeText(note);
    if (preview.textContent === note) statusLine.textContent = "Note copied.";
  } catch {
    statusLine.textContent = "Select the preview text and copy it manually.";
  }
});
download.addEventListener("click", () => {
  const file = new Blob([preview.textContent], { type: "text/plain;charset=utf-8" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(file);
  link.download = key.value + ".txt";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
});
render();
byId("builder").hidden = false;
