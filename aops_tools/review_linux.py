"""Optional GTK 4 review window. The backend owns all repository and model access."""

import json
import os
import re
import subprocess
import sys
import threading
import time
from copy import deepcopy


HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
PHASES = {
    b"AOPS_PHASE:loading": "Checking changes",
    b"AOPS_PHASE:operator": "Waiting for AOPS",
    b"AOPS_PHASE:checking": "Checking revision",
    b"AOPS_PHASE:fallback": "Trying another operator",
    b"AOPS_PHASE:answer": "Preparing answer",
}


def phase_lines(stream, notify):
    """Read bounded stderr lines. Only protocol tokens reach the UI."""
    pending = b""
    oversized = False
    with stream:
        while chunk := stream.read1(4096):
            for part in chunk.splitlines(keepends=True):
                ended = part.endswith(b"\n")
                if not oversized:
                    pending += part
                    if len(pending) > 64:
                        pending, oversized = b"", True
                if ended:
                    line = pending[:-2] if pending.endswith(b"\r\n") else pending[:-1]
                    phase = PHASES.get(line) if not oversized else None
                    if phase:
                        notify(phase)
                    pending, oversized = b"", False


class RequestProcess:
    """Allow Stop to win even if the worker is still launching the process."""
    def __init__(self):
        self.lock = threading.Lock()
        self.process = None
        self.stopped = False

    def attach(self, process):
        with self.lock:
            self.process = process
            if self.stopped:
                self.terminate()

    def terminate(self):
        if self.process is not None:
            try:
                self.process.terminate()
            except ProcessLookupError:
                pass

    def stop(self):
        with self.lock:
            self.stopped = True
            self.terminate()


def phased_request(python, backend, payload, control, notify):
    with control.lock:
        if control.stopped:
            raise ValueError("Stopped.")
    process = subprocess.Popen(
        [python, "-I", "-B", backend],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    control.attach(process)
    # communicate owns stdout and stdin; a separate reader drains stderr.
    stderr, process.stderr = process.stderr, None
    threading.Thread(target=phase_lines, args=(stderr, notify), daemon=True).start()
    return communicate_request(process, payload, 300)


def source_search(lines, query):
    """Return character offsets in displayed source lines, excluding gutters."""
    if not query:
        return []
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    return [(offset + match.start(), offset + match.end())
            for offset, text in lines for match in pattern.finditer(text)]


def related_matches(items):
    """Keep up to three well-formed local code matches. Never raises on bad input."""
    matches = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        path, line, name = item.get("path"), item.get("line"), item.get("name")
        if not isinstance(path, str) or not path or type(line) is not int or line <= 0:
            continue
        matches.append({"path": path, "line": line,
                        "name": name.strip() if isinstance(name, str) and name.strip()
                        else path.rsplit("/", 1)[-1]})
    return matches[:3]


def chat_key_sends(key, modifiers, return_keys, shift_mask, control_mask, meta_mask):
    if key not in return_keys or modifiers & shift_mask:
        return False
    return not (int(modifiers) & ~int(control_mask | meta_mask))


def remote_commits(data):
    source, revision = data.get("source", ""), data.get("revision", "")
    if not isinstance(source, str) or not re.fullmatch(r"https://github\.com/[^/]+/[^/]+/pull/\d+", source):
        return ""
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-fA-F]{40}:[0-9a-fA-F]{40}", revision):
        return ""
    head, base = revision.split(":")
    return f"Head {head[:8]} · Base {base[:8]}"


def source_preview(files, location):
    line = location.get("line")
    if type(line) is not int or line < 1:
        return ""
    for file in files:
        if file.get("path") == location.get("path"):
            for _, new, kind, text in diff_rows(file.get("patch") or ""):
                if new == line and kind in ("add", "context"):
                    return text[1:]
    return ""


def verdict_label(verdict):
    return {"REQUEST_CHANGES": "AI requested changes", "APPROVE": "AI requested no changes"}.get(verdict, verdict)


def is_comment(finding):
    return str(finding.get("severity", "")).lower() == "comment"


def record_review(reviews, path, result):
    findings, verdict, answer = result["findings"], result["verdict"], result["answer"]
    if not isinstance(findings, list) or not isinstance(verdict, str) or not isinstance(answer, str):
        raise ValueError("Invalid findings")
    updated = dict(reviews) if path else {}
    updated[path] = {"findings": [f for f in findings if not is_comment(f)], "verdict": verdict, "answer": answer}
    return updated


def review_findings(reviews):
    seen = set()
    findings = []
    for path in sorted(reviews):
        for finding in reviews[path]["findings"]:
            key = tuple(finding.get(field) for field in ("path", "line", "severity", "body"))
            if key not in seen:
                seen.add(key)
                findings.append(finding)
    return findings


def severity_label(severity):
    value = str(severity or "").lower().replace("_", " ").replace("-", " ")
    if value in ("blocker", "critical", "high", "sec01", "sec02"):
        return "Blocker"
    if value in ("should fix", "major", "medium", "sec03", "sec04"):
        return "Should fix"
    if value in ("nit", "minor", "low"):
        return "Nit"
    return "Finding"


def combined_findings(report, reviews):
    """Normalize local and AI findings without changing the source records."""
    rows = []
    for finding in (report or {}).get("findings", []):
        code = finding.get("code", "")
        rows.append(dict(path=finding["path"], line=finding["line"], body=finding["message"],
                         severity=severity_label(finding.get("severity") or code),
                         kind="Security", code=code, source="Local check"))
    for finding in review_findings(reviews):
        body = finding.get("body", "")
        marker = re.match(r"^\s*\[(Security|Functional)\]\s*", body, re.I)
        kind = finding.get("kind")
        if kind not in ("Security", "Functional"):
            kind = marker[1].title() if marker else "Functional"
        rows.append(dict(finding, body=body[marker.end():] if marker else body,
                         severity=severity_label(finding.get("severity")), kind=kind, source="AI review"))
    order = {"Blocker": 0, "Should fix": 1, "Nit": 2, "Finding": 3}
    return sorted(rows, key=lambda row: order[row["severity"]])


def review_summary(reviews, file_count):
    if not reviews:
        return "No AI review"
    if "" in reviews:
        summary = "All changes · " + verdict_label(reviews[""]["verdict"])
        scoped = sorted({verdict_label(result["verdict"]) for path, result in reviews.items() if path})
        if scoped:
            summary += " · File reviews: " + ", ".join(scoped)
        return summary
    return f"Partial review · {len(reviews)}/{file_count} files · " + ", ".join(
        dict.fromkeys(verdict_label(result["verdict"]) for result in reviews.values()))


def vapt_summary(report):
    if not report or report.get("status") not in (
            "not_requested", "passed", "missing", "expired", "blocked"):
        return "VAPT unknown"
    message = report.get("message", "")
    if not isinstance(message, str) or not message.startswith("VAPT"):
        return "VAPT unknown"
    if report["status"] in ("missing", "expired", "blocked"):
        return "Release blocked. " + message
    return message


def local_source(source):
    return isinstance(source, str) and os.path.isabs(source)


def security_summary(report):
    if not report:
        return "Local patch checks could not complete. Refresh to retry."
    status = report.get("status")
    checked, total = report.get("checked", 0), report.get("total", 0)
    label = {"passed": "Passed", "blocked": "Blocked", "incomplete": "Incomplete"}.get(status, "Incomplete")
    return f"Local checks · {label} · {checked}/{total} {'file' if total == 1 else 'files'}"


def diff_rows(patch):
    """Yield (old number, new number, kind, text) for a unified patch."""
    old = new = 0
    in_hunk = False
    for line in patch.splitlines():
        match = HUNK.match(line)
        if match:
            old, new = map(int, match.groups())
            in_hunk = True
            yield None, None, "hunk", line
        elif in_hunk and line.startswith("+"):
            yield None, new, "add", line
            new += 1
        elif in_hunk and line.startswith("-"):
            yield old, None, "remove", line
            old += 1
        elif in_hunk and line.startswith(" "):
            yield old, new, "context", line
            old += 1
            new += 1
        else:
            yield None, None, "hunk", line


def backend_request(python, backend, payload):
    """Run one backend request. communicate drains stdout while writing stdin."""
    process = subprocess.Popen(
        [python, "-I", "-B", backend],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    return communicate_request(process, payload, 300)


def communicate_request(process, payload, timeout):
    try:
        output, _ = process.communicate(json.dumps(payload).encode("utf-8"), timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise ValueError("No result was received before the timeout. Refresh before retrying.") from None
    try:
        result = json.loads(output.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ValueError("The backend returned an invalid response.") from exc
    if not isinstance(result, dict):
        raise ValueError("The backend returned an invalid response.")
    if result.get("error"):
        raise ValueError(str(result["error"]))
    if process.returncode:
        raise ValueError("The backend could not complete the request.")
    return result


def simulation_plan_error(plan):
    """Validate the editable plan before sending it to the backend."""
    if not isinstance(plan, dict):
        return "Load a simulation plan first."
    for field, maximum in (("agents", 16), ("minutes", 60), ("ratio", 1440)):
        value = plan.get(field)
        if type(value) is not int or not 1 <= value <= maximum:
            return f"Enter a whole number from 1 to {maximum} for {field}."
    for field in ("personas", "scenarios"):
        rows = plan.get(field)
        if not isinstance(rows, list) or not 1 <= len(rows) <= 8:
            return f"Add 1 to 8 {field}."
        names = set()
        for row in rows:
            if not isinstance(row, dict):
                return f"Check the {field} entries."
            for key, limit in (("name", 64), ("goal", 240)):
                value = row.get(key)
                if (not isinstance(value, str) or not value.strip() or len(value) > limit
                        or not value.isprintable()):
                    return f"Each {field} {key} must contain 1 to {limit} printable characters."
            name = row["name"].strip().casefold()
            if name in names:
                return f"Use unique names for {field}."
            names.add(name)
    return ""


def simulation_payload(action, source, revision=None, plan=None):
    payload = {"action": action, "source": source}
    if revision is not None:
        payload["revision"] = revision
    if plan is not None:
        payload["plan"] = deepcopy(plan)
    return payload


def main():
    args = sys.argv[1:]
    self_test = "--self-test" in args
    if self_test:
        args.remove("--self-test")
    if len(args) != 3 or not all(os.path.isabs(p) for p in args[:2]):
        print("Usage: review_linux.py PYTHON_ABSOLUTE_PATH BACKEND_ABSOLUTE_PATH INITIAL_SOURCE [--self-test]", file=sys.stderr)
        return 2
    python, backend, initial = args
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk, Gio, GLib, Gtk, Pango
    except (ImportError, ValueError) as exc:
        print(f"GTK 4 and PyGObject are required: {exc}", file=sys.stderr)
        return 1

    class ReviewWindow(Gtk.ApplicationWindow):
        def __init__(self, app):
            super().__init__(application=app, title="AOPS Review")
            self.set_default_size(1320, 820)
            self.set_size_request(760, 480)
            self.app = app
            self.data = None
            self.index = 0
            self.read = set()
            self.chats = {}
            self.explanations = {}
            self.chat_scope = False
            self.drafts = {}
            self.lookup_operator = None
            self.draft_versions = {}
            self.failed_chats = {}
            self.open_related = set()
            self.builder = "codex"
            self.reviewer = ""
            self.busy = False
            self.generation = 0
            self.inflight = set()
            self.active_request = None
            self.request_control = None
            self.request_phase = ""
            self.search_matches = []
            self.search_index = -1
            self.search_lines = []
            self.held_returns = set()
            self.connect("notify::is-active", lambda *_: self.held_returns.clear())
            self.composing = False
            self.inline_status = None
            self.inspector_visible = True
            self.mode = "Findings"
            self.line_offsets = {}
            self.reviews = {}
            self.finding_filter = "All"
            self.acceptance_file = None
            self.picker_epoch = 0
            self.file_picker = None
            self.load_failed = False
            self.action_button = None
            self.trace_button = None
            self.callers_button = None
            self.composer = None
            self.retry_buttons = []
            self.review_file_button = None
            self.test_error = None
            self.simulation = None
            self.simulation_window = None
            self.connect("close-request", self.close_simulation)
            self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.set_child(self.root)
            self.build_toolbar()
            self.build_panes()
            releases = Gtk.EventControllerKey()
            releases.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            releases.connect("key-released", lambda _controller, key, *_args: self.held_returns.discard(key))
            self.add_controller(releases)
            self.render()
            if self_test:
                GLib.timeout_add(30, self.run_self_test)
            elif initial:
                self.source.set_text(initial)
                GLib.idle_add(self.load_source)

        def box(self, vertical=False, spacing=8):
            return Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                           spacing=spacing)

        def label(self, text="", css=None, wrap=False):
            widget = Gtk.Label(label=text, xalign=0)
            widget.set_wrap(wrap)
            if wrap:
                widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                widget.set_max_width_chars(44)
            if css:
                widget.add_css_class(css)
            return widget

        def elide(self, widget):
            widget.set_ellipsize(Pango.EllipsizeMode.END)
            widget.set_width_chars(1)
            widget.set_hexpand(True)
            return widget

        def button(self, title, callback, icon=None):
            if icon:
                button = Gtk.Button(icon_name=icon)
                button.set_tooltip_text(title)
            else:
                button = Gtk.Button(label=title)
            button.connect("clicked", callback)
            return button

        def scroll(self, child):
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            scroll.set_propagate_natural_width(False)
            scroll.set_child(child)
            scroll.set_vexpand(True)
            return scroll

        def pad(self, widget, n=12):
            widget.set_margin_start(n)
            widget.set_margin_end(n)
            widget.set_margin_top(n)
            widget.set_margin_bottom(n)
            return widget

        def build_toolbar(self):
            bar = self.pad(self.box(), 10)
            self.root.append(bar)
            self.source = Gtk.Entry(placeholder_text="PR URL or absolute repository or file path")
            self.source.set_tooltip_text("Use Simulate directly for a clean repository or code file.")
            self.source.set_hexpand(True)
            self.source.set_size_request(220, -1)
            self.source.connect("activate", self.load_source)
            self.source.connect("changed", self.source_changed)
            bar.append(self.source)
            self.open_button = self.button("Open", self.load_source)
            bar.append(self.open_button)
            self.folder_button = self.button("Choose folder", self.choose_folder, "folder-open-symbolic")
            bar.append(self.folder_button)
            self.refresh_button = self.button("Refresh", self.refresh, "view-refresh-symbolic")
            bar.append(self.refresh_button)
            self.review_button = self.button("Review", self.review)
            self.review_button.add_css_class("suggested-action")
            bar.append(self.review_button)
            self.simulate_button = self.button("Simulate", self.open_simulation)
            bar.append(self.simulate_button)
            bar.append(self.button("Toggle inspector (Ctrl+I)", self.toggle_inspector, "sidebar-show-right-symbolic"))
            self.root.append(Gtk.Separator())
            self.notice_bar = self.box(spacing=8)
            self.notice_bar.set_margin_start(12)
            self.notice_bar.set_margin_end(12)
            self.spinner = Gtk.Spinner()
            self.notice_bar.append(self.spinner)
            self.notice = self.label("", "notice", True)
            self.notice_bar.append(self.notice)
            self.notice_bar.set_visible(False)
            self.root.append(self.notice_bar)
            self.request_bar = self.pad(self.box(spacing=8), 6)
            self.request_status = self.label("", "dim-label", True)
            self.request_status.set_hexpand(True)
            self.request_bar.append(self.request_status)
            self.request_bar.append(self.button("Stop", self.stop_request))
            self.request_bar.set_visible(False)
            self.root.append(self.request_bar)

        def build_panes(self):
            self.panes = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            self.panes.set_vexpand(True)
            self.root.append(self.panes)
            sidebar = self.pad(self.box(True), 12)
            sidebar.set_size_request(170, -1)
            self.title_label = self.elide(self.label("Review", "title-3"))
            self.title_label.set_selectable(True)
            sidebar.append(self.title_label)
            self.repo_label = self.elide(self.label("", "dim-label"))
            sidebar.append(self.repo_label)
            self.commit_label = self.label("", "dim-label", True)
            sidebar.append(self.commit_label)
            self.count_label = self.label("", "dim-label")
            sidebar.append(self.count_label)
            self.progress = Gtk.ProgressBar()
            sidebar.append(self.progress)
            self.filter = Gtk.Entry(placeholder_text="Filter files")
            self.filter.connect("changed", lambda *_: self.render_files())
            sidebar.append(self.filter)
            self.file_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
            self.file_list.add_css_class("navigation-sidebar")
            self.file_list.set_header_func(self.file_header)
            self.file_list.connect("row-selected", self.select_file)
            self.file_scroll = self.scroll(self.file_list)
            self.file_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            sidebar.append(self.file_scroll)
            self.panes.set_start_child(sidebar)
            self.panes.set_resize_start_child(False)
            self.panes.set_shrink_start_child(False)

            self.inner = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            self.panes.set_end_child(self.inner)
            self.panes.set_shrink_end_child(False)
            center = self.box(True, 0)
            center.set_size_request(240, -1)
            header = self.pad(self.box(), 10)
            self.path_label = self.elide(self.label("Diff", "heading"))
            self.path_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            self.path_label.set_selectable(True)
            self.path_label.set_single_line_mode(True)
            header.append(self.path_label)
            self.mark = self.button("Mark read", self.mark_read)
            self.mark.set_tooltip_text("Toggle reviewed status (Ctrl+Shift+M)")
            header.append(self.mark)
            self.previous = self.button("Previous file (Alt+Left)", lambda *_: self.go(self.index - 1), "go-previous-symbolic")
            self.next = self.button("Next file (Alt+Right)", lambda *_: self.go(self.index + 1), "go-next-symbolic")
            header.append(self.previous)
            header.append(self.next)
            center.append(header)
            search = self.box(spacing=4)
            self.search_entry = Gtk.SearchEntry(placeholder_text="Find in diff")
            self.search_entry.set_hexpand(True)
            self.search_entry.connect("changed", self.search_changed)
            self.search_entry.connect("activate", lambda *_: self.move_search(1))
            search.append(self.search_entry)
            self.search_count = self.label("", "dim-label")
            search.append(self.search_count)
            search.append(self.button("Previous match", lambda *_: self.move_search(-1), "go-up-symbolic"))
            search.append(self.button("Next match", lambda *_: self.move_search(1), "go-down-symbolic"))
            search.append(self.button("Close search", self.close_search, "window-close-symbolic"))
            search_keys = Gtk.EventControllerKey()
            search_keys.connect("key-pressed", self.search_key)
            self.search_entry.add_controller(search_keys)
            self.search_bar = search
            self.search_bar.set_visible(False)
            center.append(search)
            center.append(Gtk.Separator())
            self.diff = Gtk.TextView(editable=False, cursor_visible=False, monospace=True,
                                     wrap_mode=Gtk.WrapMode.WORD_CHAR)
            self.diff.set_left_margin(8)
            self.diff.set_right_margin(8)
            self.diff.set_top_margin(8)
            self.diff.set_bottom_margin(8)
            self.buffer = self.diff.get_buffer()
            self.tags = {}
            green = Gdk.RGBA()
            green.parse("rgba(38, 170, 80, 0.16)")
            red = Gdk.RGBA()
            red.parse("rgba(224, 55, 65, 0.16)")
            for kind, props in {
                "add": {"background-rgba": green},
                "remove": {"background-rgba": red},
                "hunk": {"foreground": "#687dc2"},
                "gutter": {"foreground": "#808898"},
                "target": {"background": "#d5a936", "foreground": "#211a08"},
                "match": {"background": "#ead88c", "foreground": "#211a08"},
                "active_match": {"background": "#f0a638", "foreground": "#211a08"},
            }.items():
                self.tags[kind] = self.buffer.create_tag(kind, **props)
            center.append(self.scroll(self.diff))
            self.inner.set_start_child(center)
            self.inner.set_shrink_start_child(False)
            self.inspector = self.pad(self.box(True), 12)
            self.inspector.set_size_request(230, -1)
            self.inner.set_end_child(self.inspector)
            self.inner.set_resize_end_child(False)
            self.inner.set_shrink_end_child(False)
            segments = self.box(spacing=0)
            segments.add_css_class("linked")
            self.inspector.append(segments)
            self.tabs = {}
            for name in ("Findings", "Walkthrough", "Chat"):
                tab = Gtk.ToggleButton(label=name)
                tab.set_hexpand(True)
                tab.set_tooltip_text(name + {"Findings": " (Alt+1)", "Walkthrough": " (Alt+2)", "Chat": " (Alt+3)"}[name])
                tab.connect("clicked", self.switch_mode, name)
                segments.append(tab)
                self.tabs[name] = tab
            self.panel = self.box(True, 10)
            self.panel_scroll = self.scroll(self.panel)
            self.panel_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            self.inspector.append(self.panel_scroll)
            self.composer_box = self.box(True, 6)
            self.inspector.append(self.composer_box)
            self.panes.set_position(205)
            self.inner.set_position(790)

        def message(self, text, error=False):
            self.notice.set_text(text)
            if error:
                self.notice.add_css_class("error")
            else:
                self.notice.remove_css_class("error")
            self.notice_bar.set_visible(bool(text))
            self.spinner.set_visible(self.busy)
            if self.busy:
                self.spinner.start()
            else:
                self.spinner.stop()

        def waiting(self, generation, action, started):
            if not self.busy or generation != self.generation:
                return False
            elapsed = int(time.monotonic() - started)
            if self.active_request:
                self.update_request_status(elapsed)
                return True
            if elapsed >= 5:
                self.message(f"{action} in progress, {elapsed}s elapsed.")
            return True

        def update_request_status(self, elapsed=None):
            if not self.active_request:
                return
            if elapsed is None:
                elapsed = int(time.monotonic() - self.active_request["started"])
            scope = self.active_request["path"] or "Whole PR"
            action = "Chat" if self.active_request["action"] == "chat" else "Walkthrough"
            status = f"{action} · {self.request_phase} · {elapsed}s · {scope}"
            self.request_status.set_text(status)
            self.request_status.set_tooltip_text(scope)
            if getattr(self, "inline_status", None):
                self.inline_status.set_text(f"{self.request_phase} · {elapsed}s")

        def refresh_request_panel(self):
            if self.mode == "Chat":
                self.inline_status = None
                self.clear_box(self.panel)
                self.render_chat_messages()
            elif self.mode == "Walkthrough":
                self.render_panel()

        def stop_request(self, *_):
            if not self.active_request:
                return
            chat = self.active_request["action"] == "chat"
            if self.request_control:
                self.request_control.stop()
            self.inflight.discard(self.active_request["key"])
            self.generation += 1
            self.restore_unanswered(self.active_request)
            self.active_request = self.request_control = None
            self.busy = False
            self.request_bar.set_visible(False)
            self.message("Stopped. You can retry the question." if chat else "Stopped. You can request another explanation.")
            self.refresh_request_panel()
            self.update_controls()

        def file(self):
            if self.data and self.data["files"]:
                return self.data["files"][self.index]
            return None

        def source_changed(self, *_):
            self.picker_epoch += 1
            if self.simulation and self.source.get_text().strip() != self.simulation["source"]:
                self.discard_simulation()
            if hasattr(self, "next"):
                self.update_controls()

        def source_is_current(self):
            return bool(self.data and self.source.get_text().strip() == self.data["source"])

        def update_controls(self):
            ready = self.source_is_current() and not self.busy and not self.load_failed
            self.open_button.set_sensitive(not self.busy)
            self.source.set_sensitive(not self.busy)
            self.folder_button.set_sensitive(not self.busy)
            self.refresh_button.set_sensitive(self.source_is_current() and not self.busy)
            self.review_button.set_sensitive(ready)
            for retry in self.retry_buttons:
                retry.set_sensitive(ready)
            self.simulate_button.set_sensitive(bool(self.source.get_text().strip()) and not self.busy
                                               and self.simulation_window is None)
            self.mark.set_sensitive(ready and bool(self.file()))
            files = (self.data or {}).get("files", [])
            self.previous.set_sensitive(bool(files) and self.index > 0)
            self.next.set_sensitive(bool(files) and self.index + 1 < len(files))
            if self.trace_button is not None:
                self.trace_button.set_sensitive(ready)
            if self.callers_button is not None:
                self.callers_button.set_sensitive(ready)
            if getattr(self, "action_button", None) is not None:
                can_explain = self.mode != "Walkthrough" or bool(self.file() and self.file().get("patch"))
                self.action_button.set_sensitive(ready and can_explain)
            if self.review_file_button is not None:
                self.review_file_button.set_sensitive(ready and bool(self.file()))
            if getattr(self, "plan_button", None) is not None:
                self.plan_button.set_sensitive(ready and local_source((self.data or {}).get("source")))
            if getattr(self, "clear_plan_button", None) is not None:
                self.clear_plan_button.set_sensitive(self.source_is_current() and not self.busy
                                                     and bool(self.acceptance_file))

        def open_simulation(self, *_):
            source = self.source.get_text().strip()
            if not source or self.busy:
                return
            if self.simulation_window:
                self.simulation_window.present()
                return
            revision = self.data["revision"] if self.source_is_current() and not self.load_failed else None
            if not self.simulation or (self.simulation["source"], self.simulation["loaded_revision"]) != (source, revision):
                self.discard_simulation()
                self.simulation = {"source": source, "loaded_revision": revision, "revision": None,
                                   "plan": None, "generated": None, "report": None, "saved": False}
            self.simulation_window = SimulationWindow(self, self.simulation)
            self.simulation_window.present()
            self.update_controls()
            if self.simulation["plan"] is None:
                self.simulation_window.request("simulation_plan")

        def discard_simulation(self):
            if self.simulation_window:
                self.simulation_window.stop()
                self.simulation_window.destroy()
            self.simulation_window = None
            self.simulation = None

        def close_simulation(self, *_):
            if self.request_control:
                self.request_control.stop()
            if self.simulation_window:
                self.simulation_window.stop()
            return False

        def show_picker(self, dialog, selected):
            # A native dialog needs a strong reference until GTK delivers its response.
            if self.file_picker is not None:
                return
            self.file_picker = dialog
            def finish(chooser, response):
                self.file_picker = None
                try:
                    selected(chooser, response)
                finally:
                    chooser.destroy()
            dialog.connect("response", finish)
            dialog.show()

        def choose_folder(self, *_):
            dialog = Gtk.FileChooserNative.new("Choose repository", self,
                                               Gtk.FileChooserAction.SELECT_FOLDER, "Choose", "Cancel")
            def selected(chooser, response):
                if response == Gtk.ResponseType.ACCEPT and chooser.get_file():
                    path = chooser.get_file().get_path()
                    if path:
                        self.source.set_text(path)
                        self.load_source()
            self.show_picker(dialog, selected)

        def request(self, payload, complete):
            if self.busy:
                return False
            key = json.dumps(payload, sort_keys=True)
            if key in self.inflight:
                self.message("This request is already running.")
                return False
            self.inflight.add(key)
            self.generation += 1
            generation = self.generation
            self.busy = True
            action = {"load": "Loading", "review": "Review", "chat": "Chat", "explain": "Explanation"}[payload["action"]]
            started = time.monotonic()
            interactive = payload["action"] in ("chat", "explain")
            control = RequestProcess() if interactive else None
            if interactive:
                self.request_control = control
                self.active_request = dict(payload, key=key, started=started)
                if self.data and self.data.get("lookup_id"):
                    payload = dict(payload, lookup_id=self.data["lookup_id"], lookup_files=self.data["files"])
                self.request_phase = "Request in progress"
                self.request_bar.set_visible(True)
                self.update_request_status(0)
                self.message("")
                self.refresh_request_panel()
                if payload["action"] == "chat":
                    GLib.idle_add(self.scroll_chat_end)
            else:
                self.message("Loading…" if payload["action"] == "load" else "Waiting for the AOPS operator…")
            GLib.timeout_add_seconds(1 if interactive else 2, self.waiting, generation, action, started)
            self.update_controls()
            def phase_changed(phase):
                def apply_phase():
                    if generation == self.generation and self.active_request:
                        self.request_phase = phase
                        self.update_request_status()
                    return False
                GLib.idle_add(apply_phase)
            def worker():
                try:
                    if self_test:
                        result = self.fixture(payload)
                    elif interactive:
                        result = phased_request(python, backend, payload, control, phase_changed)
                    else:
                        result = backend_request(python, backend, payload)
                    error = None
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    result, error = None, str(exc)
                def finish():
                    if generation != self.generation:
                        return False
                    self.inflight.discard(key)
                    self.busy = False
                    request = self.active_request if interactive else None
                    if interactive:
                        self.active_request = self.request_control = None
                        self.request_bar.set_visible(False)
                    failure = error
                    if failure is None:
                        try:
                            if interactive and (not isinstance(result.get("answer"), str) or not result["answer"].strip()):
                                raise ValueError("Invalid answer")
                            complete(result)
                            if interactive:
                                self.lookup_operator = result.get("lookup_operator")
                        except (KeyError, TypeError, ValueError, IndexError):
                            failure = "The backend returned an invalid response. You can retry."
                    self.message(failure or "", error=failure is not None)
                    if failure is not None and interactive:
                        self.restore_unanswered(request)
                        self.refresh_request_panel()
                    self.update_controls()
                    return False
                GLib.idle_add(finish)
            threading.Thread(target=worker, daemon=True).start()
            return True

        def load_source(self, *_):
            if self.busy:
                return False
            source = self.source.get_text().strip()
            if not source:
                self.clear_source()
                self.message("Enter a GitHub PR URL or choose a repository folder.", error=True)
                return False
            if self.data and source != self.data["source"]:
                self.clear_source()
            self.picker_epoch += 1
            if self.data and self.mode == "Findings":
                self.tabs["Findings"].grab_focus()
            self.load_failed = True
            payload = {"action": "load", "source": source}
            if self.acceptance_file and self.data and source == self.data["source"] and local_source(source):
                payload["acceptance_file"] = self.acceptance_file
            self.render_panel()
            self.request(payload, self.loaded)
            return False

        def clear_source(self):
            self.discard_simulation()
            self.data = None
            self.acceptance_file = None
            self.load_failed = False
            self.picker_epoch += 1
            self.reset_state()
            self.render()

        def reset_state(self):
            self.index = 0
            self.read.clear()
            self.chats.clear()
            self.drafts.clear()
            self.lookup_operator = None
            self.draft_versions.clear()
            self.failed_chats.clear()
            self.open_related.clear()
            self.explanations.clear()
            self.reviews.clear()
            self.finding_filter = "All"
            self.filter.set_text("")

        def loaded(self, result):
            if not all(key in result for key in ("title", "repo", "revision", "source", "files",
                                                 "findings", "verdict", "answer")):
                raise ValueError("Invalid load response")
            if not isinstance(result["files"], list) or not isinstance(result["findings"], list):
                raise ValueError("Invalid load response")
            same = self.data and all(self.data[k] == result[k] for k in ("source", "revision"))
            if self.simulation and (self.simulation["source"] != result["source"] or
                                    self.simulation["loaded_revision"] != result["revision"]):
                self.discard_simulation()
            if not self.data or self.data["source"] != result["source"] or not local_source(result["source"]):
                self.acceptance_file = None
            if not same:
                self.reset_state()
            self.data = result
            self.load_failed = False
            self.source.set_text(result["source"])
            self.render()

        def refresh(self, *_):
            if self.data and not self.busy:
                self.source.set_text(self.data["source"])
                self.load_source()

        def choose_plan(self, *_):
            if not self.source_is_current() or self.busy or self.load_failed or not local_source(self.data["source"]):
                return
            source, epoch = self.data["source"], self.picker_epoch
            dialog = Gtk.FileChooserNative.new("Choose local acceptance plan", self,
                                               Gtk.FileChooserAction.OPEN, "Choose", "Cancel")
            json_filter = Gtk.FileFilter()
            json_filter.set_name("JSON files")
            json_filter.add_pattern("*.json")
            dialog.add_filter(json_filter)
            def selected(chooser, response):
                if (response == Gtk.ResponseType.ACCEPT and not self.busy and not self.load_failed
                        and self.source_is_current() and self.data["source"] == source
                        and self.picker_epoch == epoch and chooser.get_file()):
                    path = chooser.get_file().get_path()
                    if path and os.path.isabs(path):
                        self.acceptance_file = path
                        self.load_source()
            self.show_picker(dialog, selected)

        def clear_plan(self, *_):
            if self.source_is_current() and not self.busy and self.acceptance_file:
                self.acceptance_file = None
                self.load_source()

        def toggle_inspector(self, *_):
            self.inspector_visible = not self.inspector_visible
            self.inspector.set_visible(self.inspector_visible)

        def render(self):
            data = self.data or {}
            files = data.get("files", [])
            self.title_label.set_text(data.get("title", "Review"))
            self.title_label.set_tooltip_text(data.get("title", "Review"))
            self.repo_label.set_text(data.get("repo", "Open a PR or repository"))
            commits = remote_commits(data)
            self.repo_label.set_tooltip_text("\n".join(filter(None, (data.get("repo", ""), commits))))
            self.commit_label.set_text(commits)
            self.commit_label.set_visible(bool(commits))
            self.render_progress()
            self.render_files()
            self.render_diff()
            self.render_panel()
            self.update_controls()

        def render_progress(self):
            files = (self.data or {}).get("files", [])
            adds = sum(f.get("additions", 0) for f in files)
            dels = sum(f.get("deletions", 0) for f in files)
            self.count_label.set_text(f"{len(files)} files  ·  {len(self.read)}/{len(files)} read")
            self.count_label.set_tooltip_text(f"{adds} additions, {dels} deletions")
            self.progress.set_fraction(len(self.read) / len(files) if files else 0)

        def file_header(self, row, before, *_):
            group = row.file_group
            if before is not None and before.file_group == group:
                row.set_header(None)
                return
            count = sum(f.get("group", "Code") == group for f in (self.data or {}).get("files", []))
            heading = self.label(f"{group}  ·  {count}", "dim-label")
            row.set_header(self.pad(heading, 6))

        def render_files(self):
            row = self.file_list.get_row_at_index(0)
            while row:
                self.file_list.remove(row)
                row = self.file_list.get_row_at_index(0)
            files = (self.data or {}).get("files", [])
            query = self.filter.get_text().casefold()
            selected = None
            for i, file in enumerate(files):
                path = file["path"]
                if query not in path.casefold():
                    continue
                row = Gtk.ListBoxRow()
                row.file_index = i
                row.file_group = file.get("group", "Code")
                row.set_tooltip_text(path)
                content = self.pad(self.box(True, 2), 6)
                top = self.box(spacing=5)
                top.append(self.label("✓" if path in self.read else "○", "dim-label"))
                top.append(self.elide(self.label(os.path.basename(path), "heading")))
                content.append(top)
                bottom = self.box(spacing=5)
                bottom.append(self.elide(self.label(os.path.dirname(path) or ".", "dim-label")))
                bottom.append(self.label(f"+{file.get('additions', 0)}", "add-count"))
                bottom.append(self.label(f"−{file.get('deletions', 0)}", "remove-count"))
                content.append(bottom)
                row.set_child(content)
                self.file_list.append(row)
                if i == self.index:
                    selected = row
            if selected:
                self.file_list.select_row(selected)
                GLib.idle_add(self.reveal_row, selected)

        def reveal_row(self, row):
            if row.get_parent() != self.file_list:
                return False
            adjustment = self.file_scroll.get_vadjustment()
            allocation = row.get_allocation()
            top, bottom = allocation.y, allocation.y + allocation.height
            value, page = adjustment.get_value(), adjustment.get_page_size()
            if top < value:
                adjustment.set_value(top)
            elif bottom > value + page:
                adjustment.set_value(bottom - page)
            return False

        def clear_box(self, box):
            if box is self.panel:
                self.retry_buttons.clear()
            child = box.get_first_child()
            while child:
                following = child.get_next_sibling()
                box.remove(child)
                child = following

        def select_file(self, _, row):
            if row and self.data and row.file_index != self.index:
                self.index = row.file_index
                self.show_selected_file()
                GLib.idle_add(self.reveal_row, row)

        def show_selected_file(self):
            self.render_diff()
            if self.mode != "Findings":
                self.render_panel()
                if self.mode == "Chat":
                    GLib.idle_add(self.scroll_chat_end)
                else:
                    self.panel_scroll.get_vadjustment().set_value(0)
            self.update_controls()

        def render_diff(self):
            file = self.file()
            identity = ((self.data or {}).get("source"), (self.data or {}).get("revision"),
                        file["path"] if file else None)
            if identity != getattr(self, "diff_identity", None):
                self.diff_identity = identity
                self.search_entry.set_text("")
            self.path_label.set_text(file["path"] if file else "Diff")
            self.path_label.set_tooltip_text(file["path"] if file else "Diff")
            self.mark.set_label("Mark unread" if file and file["path"] in self.read else "Mark read")
            self.buffer.set_text("")
            self.line_offsets = {}
            self.search_lines = []
            self.search_matches = []
            self.search_index = -1
            self.search_count.set_text("")
            if not file:
                self.buffer.set_text("Open a PR or repository to view its changes." if not self.data else "No changed files.")
                return
            if not file.get("patch"):
                self.buffer.set_text("No text patch is available for this file. Inspect it in the original change.")
                return
            for old, new, kind, line in diff_rows(file["patch"]):
                offset = self.buffer.get_char_count()
                if new is not None:
                    self.line_offsets[new] = offset
                gutter = f"{str(old) if old is not None else '':>5} {str(new) if new is not None else '':>5}  "
                end = self.buffer.get_end_iter()
                self.buffer.insert_with_tags(end, gutter, self.tags["gutter"])
                end = self.buffer.get_end_iter()
                if kind in ("add", "remove", "context"):
                    self.search_lines.append((end.get_offset() + 1, line[1:]))
                if kind in self.tags:
                    self.buffer.insert_with_tags(end, line + "\n", self.tags[kind])
                else:
                    self.buffer.insert(end, line + "\n")
            self.search_changed()
            self.diff.scroll_to_iter(self.buffer.get_start_iter(), 0, False, 0, 0)

        def open_search(self, *_):
            self.search_bar.set_visible(True)
            self.search_entry.grab_focus()
            self.search_entry.select_region(0, -1)

        def close_search(self, *_):
            self.search_entry.set_text("")
            self.search_bar.set_visible(False)
            self.diff.grab_focus()

        def search_key(self, _, key, _code, _state):
            if key == Gdk.KEY_Escape:
                self.close_search()
                return True
            return False

        def search_changed(self, *_):
            start, end = self.buffer.get_bounds()
            for tag in ("match", "active_match"):
                self.buffer.remove_tag(self.tags[tag], start, end)
            query = self.search_entry.get_text()
            self.search_matches = source_search(self.search_lines, query)
            self.search_index = -1
            self.search_count.set_text(f"0/{len(self.search_matches)}" if query else "")
            for left, right in self.search_matches:
                self.buffer.apply_tag(self.tags["match"], self.buffer.get_iter_at_offset(left),
                                      self.buffer.get_iter_at_offset(right))
            if self.search_matches:
                self.move_search(1)

        def move_search(self, direction):
            if not self.search_matches:
                return
            start, end = self.buffer.get_bounds()
            self.buffer.remove_tag(self.tags["active_match"], start, end)
            self.buffer.remove_tag(self.tags["target"], start, end)
            if self.search_index < 0:
                self.search_index = 0 if direction > 0 else len(self.search_matches) - 1
            else:
                self.search_index = (self.search_index + direction) % len(self.search_matches)
            left, right = self.search_matches[self.search_index]
            start, end = self.buffer.get_iter_at_offset(left), self.buffer.get_iter_at_offset(right)
            self.buffer.apply_tag(self.tags["active_match"], start, end)
            self.diff.scroll_to_iter(start, 0.1, True, 0, 0.3)
            self.search_count.set_text(f"{self.search_index + 1}/{len(self.search_matches)}")

        def mark_read(self, *_):
            file = self.file()
            if file and self.source_is_current():
                path = file["path"]
                self.read.symmetric_difference_update({path})
                self.mark.set_label("Mark unread" if path in self.read else "Mark read")
                self.render_progress()
                self.render_files()
                if self.mode == "Walkthrough":
                    self.render_panel()

        def switch_mode(self, _, name):
            opening_chat = name == "Chat" and self.mode != "Chat"
            self.mode = name
            self.render_panel()
            self.panel_scroll.get_vadjustment().set_value(0)
            if opening_chat and self.composer:
                self.composer.grab_focus()
                GLib.idle_add(self.scroll_chat_end)

        def show_mode(self, name):
            if not self.inspector_visible:
                self.toggle_inspector()
            self.switch_mode(None, name)

        def render_panel(self):
            focus = self.get_focus()
            restore_focus = bool(self.composer and focus and
                                 (focus == self.composer or focus.is_ancestor(self.composer)))
            if restore_focus:
                # Move focus before removing the old TextView.
                self.tabs["Chat"].grab_focus()
            self.action_button = None
            self.trace_button = None
            self.callers_button = None
            self.composer = None
            self.composing = False
            self.inline_status = None
            self.review_file_button = None
            self.plan_button = None
            self.clear_plan_button = None
            self.clear_box(self.panel)
            self.clear_box(self.composer_box)
            for name, tab in self.tabs.items():
                tab.set_active(name == self.mode)
            data = self.data or {}
            file = self.file()
            if self.mode == "Findings":
                self.render_findings(data)
            elif self.mode == "Walkthrough":
                self.render_walkthrough(data, file)
            else:
                self.render_chat(file)
            self.update_controls()
            if restore_focus and self.composer:
                self.composer.grab_focus()

        def paragraph(self, text):
            widget = self.label(str(text), wrap=True)
            widget.set_selectable(True)
            self.panel.append(widget)

        def location_button(self, location):
            path, line = location.get("path", ""), location.get("line", 0)
            title = f"{path}:{line}" if isinstance(line, int) and line > 0 else path
            button = self.button(title or "Unknown location", lambda *_: self.jump(location))
            child = button.get_child()
            if isinstance(child, Gtk.Label):
                child.set_ellipsize(Pango.EllipsizeMode.NONE)
                child.set_wrap(True)
                child.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                child.set_width_chars(1)
                child.set_max_width_chars(30)
            preview = source_preview((self.data or {}).get("files", []), location)
            button.set_tooltip_text(title + ("\n" + preview if preview else ""))
            button.set_halign(Gtk.Align.FILL)
            return button

        def show_citations(self, citations):
            for citation in citations or []:
                if isinstance(citation, dict) and citation.get("path"):
                    self.panel.append(self.location_button(citation))

        def render_findings(self, data):
            comments = [f for f in data.get("findings", []) if is_comment(f)]
            report = None if self.load_failed else data.get("security")
            findings = [] if self.load_failed else combined_findings(report, self.reviews)
            self.panel.append(self.label("Release checks", "heading"))
            self.paragraph(security_summary(report))
            self.panel.append(self.label(vapt_summary(None if self.load_failed else data.get("vapt")), wrap=True))
            self.panel.append(self.label("Checks cover visible patches. AI review cannot approve a release.",
                                         "dim-label", True))
            self.panel.append(self.label("Review status unavailable until refresh succeeds" if self.load_failed else
                                         review_summary(self.reviews, len(data.get("files", []))), wrap=True))
            if self.reviews and not self.load_failed:
                detail = Gtk.Expander(label="Review scopes and coverage")
                details = self.box(True, 4)
                for path in sorted(self.reviews):
                    result = self.reviews[path]
                    details.append(self.label((path or "All changes") + " · " + verdict_label(result["verdict"]),
                                              "heading", True))
                    if result["answer"]:
                        details.append(self.label(result["answer"], wrap=True))
                detail.set_child(details)
                self.panel.append(detail)
            if local_source(data.get("source")):
                plans = self.box(spacing=4)
                self.plan_button = self.button("Choose plan", self.choose_plan)
                plans.append(self.plan_button)
                self.clear_plan_button = self.button("Clear", self.clear_plan)
                plans.append(self.clear_plan_button)
                self.panel.append(plans)
                if self.acceptance_file:
                    self.panel.append(self.label("Local plan selected", "dim-label"))
            if self.file():
                review_file = self.button("Review this file", lambda *_: self.review(file_only=True))
                self.review_file_button = review_file
                self.panel.append(review_file)
            self.panel.append(Gtk.Separator())
            self.panel.append(self.label("Findings" if self.load_failed else f"Findings · {len(findings)}", "heading"))
            self.finding_buttons = {}
            if not self.load_failed:
                selector = self.box(spacing=0)
                selector.add_css_class("linked")
                for kind in ("All", "Security", "Functional"):
                    count = len(findings) if kind == "All" else sum(f["kind"] == kind for f in findings)
                    button = Gtk.ToggleButton(label=f"{kind} ({count})")
                    button.set_hexpand(True)
                    button.add_css_class("finding-filter")
                    button.set_active(kind == self.finding_filter)
                    button.connect("clicked", self.select_finding_type, kind)
                    self.finding_buttons[kind] = button
                    selector.append(button)
                self.panel.append(selector)
            visible = [f for f in findings if self.finding_filter == "All" or f["kind"] == self.finding_filter]
            if not visible:
                self.paragraph("Findings unavailable until refresh succeeds." if self.load_failed else
                               "No findings match this filter." if findings else "No findings returned.")
            for finding in visible:
                self.render_finding(finding)
            self.panel.append(Gtk.Separator())
            self.panel.append(self.label(f"GitHub comments  ·  {len(comments)}", "heading"))
            if self.load_failed and comments:
                self.paragraph("Comments from the previous load.")
            if self.reviews and comments:
                self.paragraph("GitHub comments are separate. Check them on GitHub.")
            if not comments:
                self.paragraph("No comments loaded.")
            for comment in comments:
                self.render_finding(comment)

        def select_finding_type(self, button, kind):
            if self.finding_filter == kind:
                button.set_active(True)
                return
            self.finding_filter = kind
            self.render_panel()
            self.finding_buttons[kind].grab_focus()

        def render_finding(self, finding):
            comment = is_comment(finding)
            self.panel.append(Gtk.Separator())
            if not comment:
                heading = " · ".join(filter(None, (finding["severity"], finding["kind"], finding.get("code"))))
                self.panel.append(self.label(heading, "heading", True))
                self.panel.append(self.label(finding["source"], "dim-label"))
            else:
                self.panel.append(self.label("GitHub comment", "heading"))
            self.panel.append(self.location_button(finding))
            if not finding.get("line"):
                self.panel.append(self.label("No current line available", "dim-label", True))
            self.paragraph(finding.get("body", ""))
            actions = self.box(vertical=True, spacing=4)
            suggestion = finding.get("suggestion") if not comment else None
            if suggestion:
                self.panel.append(self.label("Suggested change", "heading"))
                for sign, key, style in (("− ", "original", "error"), ("+ ", "code", "success")):
                    row = self.label(sign + suggestion[key], "monospace", wrap=True)
                    row.add_css_class(style)
                    self.panel.append(row)
                self.panel.append(self.button("Copy code", lambda *_: self.copy_suggestion(suggestion["code"])))
                self.panel.append(self.label("How to test", "heading"))
                self.paragraph(suggestion["test"])
            elif not comment and finding.get("fix"):
                self.panel.append(self.label("Suggested fix and test", "heading"))
                self.paragraph(finding["fix"])
                actions.append(self.button("Copy fix and test", lambda *_: self.copy_suggestion(finding["fix"])))
            actions.append(self.button("Copy context", lambda *_: self.copy_finding(finding)))
            ask = self.button("Ask about this", lambda *_: self.ask_finding(finding))
            ask.set_sensitive(self.source_is_current() and not self.busy and not self.load_failed
                              and self.can_ask_finding(finding))
            actions.append(ask)
            self.panel.append(actions)

        def can_ask_finding(self, finding):
            return any(f["path"] == finding.get("path") and bool(f.get("patch"))
                       for f in (self.data or {}).get("files", []))

        def copy_suggestion(self, text):
            Gdk.Display.get_default().get_clipboard().set(text)
            self.message("Suggestion copied.")

        def finding_context(self, finding):
            body = finding.get("body", "")
            if finding.get("fix"):
                body += "\n\nSuggested fix and test\n" + finding["fix"]
            return body

        def copy_finding(self, finding):
            path = finding.get("path", "")
            line = finding.get("line", 0)
            location = f"{path}:{line}" if line else path
            Gdk.Display.get_default().get_clipboard().set(location + "\n" + self.finding_context(finding))
            self.message("Finding context copied.")

        def ask_finding(self, finding):
            if not self.source_is_current() or self.busy or self.load_failed or not self.can_ask_finding(finding):
                return
            path = finding.get("path", "")
            self.chat_scope = True
            question = ("Explain the cause, propose a fix, and suggest a test for this finding in "
                        + path + ": " + self.finding_context(finding))
            self.drafts[path] = "\n\n".join(filter(None, (self.drafts.get(path), question)))
            self.mode = "Chat"
            if self.file() and self.file()["path"] == path:
                self.render_panel()
            self.jump(finding)
            if self.composer:
                self.composer.grab_focus()

        def render_walkthrough(self, data, file):
            files = data.get("files", [])
            self.panel.append(self.label("Walkthrough", "title-3"))
            if data.get("overview"):
                self.paragraph(data["overview"])
            if not file:
                self.paragraph("Open a change to start the walkthrough.")
                return
            self.panel.append(self.label(f"Step {self.index + 1} of {len(files)}", "heading"))
            self.paragraph(file["path"])
            self.paragraph(file.get("summary") or "No summary available.")
            if file.get("landmarks"):
                self.panel.append(self.label("Jump to code", "heading"))
                for point in file["landmarks"]:
                    link = self.location_button({"path": file["path"], "line": point["line"]})
                    link.get_child().set_text(f"{point['name']} · L{point['line']}")
                    link.add_css_class("flat")
                    self.panel.append(link)
            if file.get("cases"):
                self.panel.append(self.label("Scenarios in related tests", "heading"))
                for case in file["cases"]:
                    link = self.location_button(case)
                    link.get_child().set_text(case["name"])
                    link.add_css_class("flat")
                    self.panel.append(link)
            steps = self.box(spacing=4)
            prev = self.button("Previous", lambda *_: self.go(self.index - 1))
            nxt = self.button("Next", lambda *_: self.go(self.index + 1))
            prev.set_sensitive(self.index > 0)
            nxt.set_sensitive(self.index + 1 < len(files))
            steps.append(prev)
            steps.append(nxt)
            self.panel.append(steps)
            self.panel.append(self.button("Mark unread" if file["path"] in self.read else "Mark read", self.mark_read))
            related = file.get("related") or []
            if related:
                trace = self.button("Trace across files in Chat", lambda *_: self.trace_files(file, related))
                trace.set_tooltip_text("Prepare a question about the related files. Review it before sending.")
                self.trace_button = trace
                self.panel.append(trace)
                self.panel.append(self.label("Related files", "heading"))
                for path in related:
                    if any(f["path"] == path for f in files):
                        self.panel.append(self.location_button({"path": path}))
            if file["path"] in self.explanations:
                explanation = self.explanations[file["path"]]
                self.panel.append(self.label("Previous explanation", "heading"))
                self.paragraph(explanation["answer"])
                self.show_citations(explanation.get("citations"))
            if self.active_request and self.active_request["action"] == "explain" and self.active_request["path"] == file["path"]:
                self.show_inline_status()
            self.action_button = self.button("Dive deeper" if file["path"] not in self.explanations else
                                             "Refresh explanation", self.explain)
            self.panel.append(self.action_button)
            self.panel.append(self.label("Sends relevant excerpts from this file to your AOPS operator.",
                                         "dim-label", True))

        def trace_files(self, file, related):
            self.chat_scope = False
            paths = ", ".join([file["path"], *related[:3]])
            question = (f"Trace one user action through {paths}. Explain what changed, where it can fail "
                        "and one test to check. Separate tested behavior from assumptions.")
            self.show_mode("Chat")
            self.fill_draft("\n\n".join(filter(None, (self.drafts.get(""), question))))

        def show_inline_status(self):
            self.inline_status = self.label("", "dim-label", True)
            self.panel.append(self.inline_status)
            self.update_request_status()

        def chat_path(self):
            file = self.file()
            return file["path"] if file and self.chat_scope else ""

        def render_chat(self, file):
            scope = Gtk.DropDown.new_from_strings(["Whole PR", "Current file"])
            scope.set_selected(1 if file and self.chat_scope else 0)
            scope.set_sensitive(bool(file))
            self.composer_box.append(scope)
            path = self.chat_path()
            disclosure = ("Sends relevant excerpts from this file to your AOPS operator." if path else
                          "Sends relevant excerpts from this change to your AOPS operator.")
            self.composer_box.append(self.label(disclosure, "dim-label", True))
            self.render_chat_messages()
            entry = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
            entry.set_accepts_tab(False)
            entry.set_left_margin(6)
            entry.set_right_margin(6)
            entry.set_top_margin(6)
            entry.set_bottom_margin(6)
            entry.set_tooltip_text("Enter sends. Shift+Enter adds a line.")
            buffer = entry.get_buffer()
            buffer.set_text(self.drafts.get(path, ""))
            buffer.connect("changed", lambda b: self.draft_changed(path, b))
            self.composer = entry
            editor = Gtk.ScrolledWindow()
            editor.set_size_request(-1, 76)
            editor.set_child(entry)
            self.composer_box.append(editor)
            send = lambda *_: self.chat(self.buffer_text(buffer), path)
            self.action_button = self.button("Send", send)
            self.action_button.set_tooltip_text("Send question")
            self.composer_box.append(self.label("Enter to send · Shift+Enter for a new line", "dim-label", True))
            keys = Gtk.EventControllerKey()
            keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            entry.connect("preedit-changed", lambda _, text: setattr(self, "composing", bool(text)))
            def send_key(_, key, _code, state):
                relevant = (Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.CONTROL_MASK |
                            Gdk.ModifierType.META_MASK | Gdk.ModifierType.SUPER_MASK |
                            Gdk.ModifierType.ALT_MASK)
                if self.composing or not chat_key_sends(
                        key, state & relevant, (Gdk.KEY_Return, Gdk.KEY_KP_Enter),
                        Gdk.ModifierType.SHIFT_MASK, Gdk.ModifierType.CONTROL_MASK,
                        Gdk.ModifierType.META_MASK | Gdk.ModifierType.SUPER_MASK):
                    return False
                if key not in self.held_returns:
                    self.held_returns.add(key)
                    send()
                return True
            keys.connect("key-pressed", send_key)
            entry.add_controller(keys)
            self.composer_box.append(self.action_button)
            def change_scope(widget, _):
                self.chat_scope = widget.get_selected() == 1
                self.render_panel()
                GLib.idle_add(self.scroll_chat_end)
            scope.connect("notify::selected", change_scope)

        def render_chat_messages(self):
            path = self.chat_path()
            self.panel.append(self.label("File chat" if path else "Whole PR chat", "title-3"))
            if path:
                self.paragraph(path)
            turns = self.chats.get(path, [])
            if not turns:
                self.paragraph("Ask a question about the change.")
                if not path:
                    suggestion = self.button("What changed and where do I start?",
                                             lambda *_: self.fill_draft("What changed and where do I start?"))
                    suggestion.set_tooltip_text("Fill the draft with a question about where to start.")
                    suggestion.get_child().set_wrap(True)
                    suggestion.get_child().set_width_chars(1)
                    self.panel.append(suggestion)
            for number, turn in enumerate(turns):
                self.panel.append(Gtk.Separator())
                self.panel.append(self.label(turn["role"].capitalize(), "heading"))
                self.paragraph(turn["text"])
                self.show_citations(turn.get("citations"))
                self.show_related(turn.get("related"), (path, number))
            if path and len(turns) > 1:
                self.callers_button = self.button("Check callers and tests", lambda *_: self.check_callers(path))
                self.callers_button.add_css_class("flat")
                self.callers_button.set_halign(Gtk.Align.START)
                self.callers_button.set_tooltip_text(
                    "Prepare a draft in Whole PR chat that asks about callers and existing tests "
                    "for your last question. Nothing is sent until you press Send.")
                self.panel.append(self.callers_button)
            for question in self.failed_chats.get(path, {}):
                if (self.active_request and self.active_request["action"] == "chat"
                        and self.active_request["path"] == path and self.active_request["question"] == question):
                    continue
                self.panel.append(Gtk.Separator())
                self.panel.append(self.label("You · Unanswered", "heading"))
                self.paragraph(question)
                retry = self.button("Retry question", lambda *_, q=question: self.chat(q, path, retry=True))
                self.retry_buttons.append(retry)
                self.panel.append(retry)
            if self.active_request and self.active_request["action"] == "chat" and self.active_request["path"] == path:
                self.panel.append(Gtk.Separator())
                self.panel.append(self.label("You · Pending", "heading"))
                self.paragraph(self.active_request["question"])
                self.show_inline_status()

        def show_related(self, matches, key):
            if not matches:
                return
            links = self.box(True, 4)
            for match in matches:
                link = self.location_button(match)
                link.get_child().set_text(f"{match['name']} · {match['path']}:{match['line']}")
                link.add_css_class("flat")
                links.append(link)
            expander = Gtk.Expander(label="Related code and tests")
            expander.set_child(links)
            expander.set_expanded(key in self.open_related)
            expander.connect("notify::expanded", lambda e, _: self.related_toggled(e, key))
            self.panel.append(expander)

        def related_toggled(self, expander, key):
            if expander.get_expanded():
                self.open_related.add(key)
            else:
                self.open_related.discard(key)

        def check_callers(self, path):
            turns = self.chats.get(path, [])
            if (len(turns) < 2 or not path or self.chat_path() != path or not self.source_is_current()
                    or self.busy or self.load_failed):
                return
            prepared = (f"My question about {path} was\n{turns[-2]['text']}\n\n"
                        "Check the callers and existing tests across this PR. Cite the relevant lines "
                        "and flag any missing evidence before suggesting a fix.")
            existing = self.drafts.get("", "")
            self.chat_scope = False
            self.show_mode("Chat")
            self.fill_draft(existing if prepared in existing else "\n\n".join(filter(None, (existing, prepared))))
            GLib.idle_add(self.scroll_chat_end)

        def fill_draft(self, text):
            self.drafts[self.chat_path()] = text
            if self.composer:
                self.composer.get_buffer().set_text(text)
                self.composer.grab_focus()

        def draft_changed(self, path, buffer):
            self.drafts[path] = self.buffer_text(buffer)
            self.draft_versions[path] = self.draft_versions.get(path, 0) + 1

        def set_draft(self, path, text):
            if self.mode == "Chat" and self.chat_path() == path and self.composer:
                self.composer.get_buffer().set_text(text)
            else:
                self.drafts[path] = text
                self.draft_versions[path] = self.draft_versions.get(path, 0) + 1

        def restore_unanswered(self, request):
            if not request or request["action"] != "chat":
                return
            path, question = request["path"], request["question"]
            version = request.get("cleared_version")
            restored_version = None
            if version is not None and self.draft_versions.get(path, 0) == version:
                self.set_draft(path, question)
                restored_version = self.draft_versions.get(path, 0)
            self.failed_chats.setdefault(path, {})[question] = restored_version

        def buffer_text(self, buffer):
            return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

        def scroll_chat_end(self):
            if self.mode == "Chat":
                adjustment = self.panel_scroll.get_vadjustment()
                adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
            return False

        def go(self, index):
            if self.data and 0 <= index < len(self.data["files"]):
                self.index = index
                if self.filter.get_text().casefold() not in self.file()["path"].casefold():
                    self.filter.set_text("")
                self.render_files()
                self.show_selected_file()

        def jump(self, finding):
            if not self.data:
                return
            for i, file in enumerate((self.data or {}).get("files", [])):
                if file["path"] == finding.get("path"):
                    if self.search_entry.get_text():
                        self.close_search()
                    if i != self.index:
                        self.go(i)
                    else:
                        self.buffer.remove_tag(self.tags["target"], *self.buffer.get_bounds())
                    line = finding.get("line", 0)
                    offset = self.line_offsets.get(line)
                    if offset is not None:
                        if not self.busy and not self.notice.has_css_class("error"):
                            self.message("")
                        start = self.buffer.get_iter_at_offset(offset)
                        end = start.copy()
                        end.forward_line()
                        self.buffer.apply_tag(self.tags["target"], start, end)
                        GLib.idle_add(self.reveal_line, offset)
                    elif line:
                        self.message("This line is not in the available patch. Inspect the original change.")
                    elif "line" in finding:
                        self.message("No current line is available for this location.")
                    return
            self.message("This location is outside the loaded file list.")

        def reveal_line(self, offset):
            if offset <= self.buffer.get_char_count():
                self.diff.scroll_to_iter(self.buffer.get_iter_at_offset(offset), 0.1, True, 0, 0.3)
            return False

        def payload(self, action, path="", question=""):
            turns = self.chats.get(path, []) if action == "chat" else []
            history = [{"role": t["role"], "text": t["text"]} for t in turns]
            return {"action": action, "source": self.data["source"], "revision": self.data["revision"],
                    "path": path, "question": question, "history": history,
                    "builder": self.builder, "reviewer": self.reviewer,
                    "lookup_operator": self.lookup_operator if action in ("chat", "explain") else None}

        def review(self, *_, file_only=False):
            if not self.source_is_current() or self.busy or self.load_failed:
                return
            dialog = Gtk.Dialog(title="Review change", transient_for=self, modal=True)
            dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
            dialog.add_button("Start review", Gtk.ResponseType.OK)
            content = self.pad(self.box(True))
            content.append(self.label("Which operator built this change?", "heading"))
            builders = ["codex", "claude", "antigravity", "human"]
            builder = Gtk.DropDown.new_from_strings(["Codex", "Claude", "Antigravity", "Human"])
            builder.set_selected(builders.index(self.builder))
            content.append(builder)
            content.append(self.label("Preferred reviewer", "heading"))
            reviewers = ["", "codex", "claude", "antigravity"]
            reviewer = Gtk.DropDown.new_from_strings(["Automatic", "Codex", "Claude", "Antigravity"])
            reviewer.set_selected(reviewers.index(self.reviewer))
            content.append(reviewer)
            note = self.label("", "dim-label", True)
            content.append(note)
            def validate(*_):
                valid = builders[builder.get_selected()] != reviewers[reviewer.get_selected()]
                dialog.set_response_sensitive(Gtk.ResponseType.OK, valid)
                note.set_text("AOPS may fall back to another independent reviewer." if valid else
                              "Choose a reviewer other than the builder.")
            builder.connect("notify::selected", validate)
            reviewer.connect("notify::selected", validate)
            validate()
            content.append(self.label("Review scope", "heading"))
            file = self.file()
            scopes = Gtk.DropDown.new_from_strings(["Whole PR", "Current file"] if file else ["Whole PR"])
            if file and file_only:
                scopes.set_selected(1)
            content.append(scopes)
            sections = self.data.get("sections", 1)
            if sections > 1:
                warning = self.label(f"Whole PR uses {sections} independent sections. Cross-section behavior may be missed.", wrap=True)
                warning.set_visible(scopes.get_selected() == 0)
                scopes.connect("notify::selected", lambda *_: warning.set_visible(scopes.get_selected() == 0))
                content.append(warning)
            if file:
                content.append(self.label(file["path"], "dim-label", True))
            content.append(self.label("Start review sends the selected diff to the configured AOPS review operator.", wrap=True))
            dialog.get_content_area().append(content)
            def response(d, result):
                self.builder = builders[builder.get_selected()]
                self.reviewer = reviewers[reviewer.get_selected()]
                path = file["path"] if file and scopes.get_selected() == 1 else ""
                d.destroy()
                if result == Gtk.ResponseType.OK:
                    self.request(self.payload("review", path), lambda result: self.reviewed(result, path))
            dialog.connect("response", response)
            dialog.present()

        def reviewed(self, result, path):
            self.reviews = record_review(self.reviews, path, result)
            self.mode = "Findings"
            self.render_panel()

        def explain(self, *_):
            if self.source_is_current() and self.file() and not self.busy and not self.load_failed:
                path = self.file()["path"]
                self.request(self.payload("explain", path), lambda result: self.explained(path, result))

        def explained(self, path, result):
            self.explanations[path] = {"answer": result["answer"], "citations": result.get("citations", [])}
            if self.mode == "Walkthrough" and self.file() and self.file()["path"] == path:
                self.render_panel()

        def chat(self, question, path, retry=False):
            if not self.source_is_current() or self.busy or self.load_failed or self.composing or not question.strip():
                return
            if path != self.chat_path() or (self.chat_scope and not self.file()):
                return
            def answered(result):
                answer = result["answer"]
                self.chats.setdefault(path, []).extend([
                    {"role": "user", "text": question},
                    {"role": "assistant", "text": answer, "citations": result.get("citations", []),
                     "related": related_matches(result.get("related_lines"))}])
                self.failed_chats.get(path, {}).pop(question, None)
                if self.mode == "Chat" and self.chat_path() == path:
                    self.refresh_request_panel()
                    GLib.idle_add(self.scroll_chat_end)
            if self.request(self.payload("chat", path, question), answered):
                restored_version = self.failed_chats.get(path, {}).get(question)
                untouched = restored_version is not None and self.draft_versions.get(path, 0) == restored_version
                if self.drafts.get(path) == question and (not retry or untouched):
                    self.set_draft(path, "")
                    self.active_request["cleared_version"] = self.draft_versions.get(path, 0)

        def fixture(self, payload):
            if payload["action"] in ("chat", "explain"):
                return {"answer": "Check the changed line.", "citations": [{"path": "one.py", "line": 1}]}
            return {"title": "Test change", "repo": "Local fixture", "revision": "test",
                    "source": "/fixture", "verdict": "Not reviewed", "answer": "", "findings": [],
                    "security": {"status": "blocked", "checked": 2, "total": 2,
                        "findings": [{"code": "SEC02", "path": "two.py", "line": 1,
                                      "message": "Enable TLS verification."}]},
                    "vapt": {"status": "not_requested", "message": "VAPT not requested"},
                    "overview": "Update one file and add a test.",
                    "files": [{"path": "one.py", "additions": 1, "deletions": 1, "summary": "Update one",
                               "patch": "@@ -1 +1 @@\n-old\n+new", "status": "modified",
                               "group": "Code", "related": ["two.py"]},
                              {"path": "two.py", "additions": 1, "deletions": 0, "summary": "Add two",
                               "patch": "@@ -0,0 +1 @@\n+two", "status": "modified",
                               "group": "Tests", "related": ["one.py"]}]}

        def run_self_test(self):
            if not self.data:
                if not self.busy:
                    self.source.set_text("/fixture")
                    self.source.emit("activate")
                return True
            try:
                import io
                phases = []
                stderr = (b"untrusted output\n" + b"x" * 100 + b"AOPS_PHASE:operator\n"
                          b"AOPS_PHASE:loading\nAOPS_PHASE:operator\nAOPS_PHASE:checking\n"
                          b"AOPS_PHASE:fallback\nAOPS_PHASE:answer\n")
                phase_lines(io.BufferedReader(io.BytesIO(stderr), buffer_size=3), phases.append)
                assert phases == ["Checking changes", "Waiting for AOPS", "Checking revision",
                                  "Trying another operator", "Preparing answer"]
                assert source_search([(10, "Old [A]"), (30, "new [a]")], "[a]") == [(14, 17), (34, 37)]
                assert source_search([(0, "text")], "") == []
                assert chat_key_sends(1, 0, (1, 2), 1, 2, 4)
                assert chat_key_sends(2, 2, (1, 2), 1, 2, 4)
                assert not chat_key_sends(1, 3, (1, 2), 1, 2, 4)
                assert not chat_key_sends(3, 0, (1, 2), 1, 2, 4)
                remote = {"source": "https://github.com/org/repo/pull/12",
                          "revision": "a" * 40 + ":" + "b" * 40}
                assert remote_commits(remote) == "Head aaaaaaaa · Base bbbbbbbb"
                assert not remote_commits(dict(remote, source="/local/repo"))
                files = [{"path": "one.py", "patch": "@@ -2 +3 @@\n-old\n+new"}]
                assert source_preview(files, {"path": "one.py", "line": 3}) == "new"
                assert not source_preview(files, {"path": "one.py", "line": 2})
                self.switch_mode(None, "Findings")
                assert security_summary(self.data["security"]) == "Local checks · Blocked · 2/2 files"
                self.jump({"path": "one.py", "line": 0})
                assert self.notice_bar.get_visible()
                self.jump(combined_findings(self.data["security"], self.reviews)[0])
                assert not self.notice_bar.get_visible()
                assert self.file()["path"] == "two.py"
                self.go(0)
                row = self.file_list.get_row_at_index(1)
                self.file_list.select_row(row)
                assert self.file()["path"] == "two.py"
                assert self.buffer.get_text(self.buffer.get_start_iter(), self.buffer.get_end_iter(), True).endswith("+two\n")
                self.mark.emit("clicked")
                assert "two.py" in self.read
                assert 1 in self.line_offsets
                self.source.set_text("/different")
                self.switch_mode(None, "Walkthrough")
                assert not self.action_button.get_sensitive()
                self.source.set_text("/fixture")
                self.busy = True
                self.switch_mode(None, "Chat")
                assert not self.action_button.get_sensitive()
                self.busy = False
                self.update_controls()
                assert self.action_button.get_sensitive()
                finding = {"path": "one.py", "line": 1, "severity": "Nit", "body": "[Functional] Check the input."}
                security = {"path": "one.py", "line": 1, "severity": "High", "body": "[Security] Check access."}
                comment = {"path": "two.py", "line": 0, "severity": "comment", "body": "Comment"}
                self.data["findings"] = [comment]
                self.reviewed({"findings": [finding, security], "verdict": "Incomplete · No verdict",
                               "answer": "One section was not reviewed."}, "")
                self.reviewed({"findings": [], "verdict": "APPROVE", "answer": "Checked one file."}, "one.py")
                assert self.reviews[""]["verdict"] == "Incomplete · No verdict"
                assert review_findings(self.reviews) == [finding, security]
                mixed = combined_findings(self.data["security"], self.reviews)
                assert [(f["severity"], f["kind"]) for f in mixed] == [
                    ("Blocker", "Security"), ("Blocker", "Security"), ("Nit", "Functional")]
                assert mixed[-1]["body"] == "Check the input."
                def panel_labels():
                    labels = []
                    child = self.panel.get_first_child()
                    while child:
                        if isinstance(child, Gtk.Label):
                            labels.append(child.get_text())
                        child = child.get_next_sibling()
                    return labels
                labels = panel_labels()
                assert "Local checks · Blocked · 2/2 files" in labels and "Blocker · Security · SEC02" in labels
                assert "All changes · Incomplete · No verdict · File reviews: AI requested no changes" in labels
                assert "VAPT not requested" in labels
                assert labels.count("GitHub comments are separate. Check them on GitHub.") == 1
                assert [button.get_label() for button in self.finding_buttons.values()] == [
                    "All (3)", "Security (2)", "Functional (1)"]
                self.finding_buttons["Functional"].emit("clicked")
                labels = panel_labels()
                assert self.finding_filter == "Functional"
                assert "Nit · Functional" in labels and "Blocker · Security · SEC02" not in labels
                assert "Local checks · Blocked · 2/2 files" in labels and "GitHub comments  ·  1" in labels
                refreshed = self.fixture({"action": "load"})
                refreshed["findings"] = [dict(comment, body="Updated comment")]
                self.loaded(refreshed)
                assert "Local checks · Blocked · 2/2 files" in panel_labels()
                assert review_findings(self.reviews) == [finding, security]
                assert self.finding_filter == "Functional"
                assert self.data["findings"][0]["body"] == "Updated comment"
                self.drafts["one.py"] = "Existing draft"
                self.ask_finding(finding)
                assert self.drafts["one.py"].startswith("Existing draft")
                assert self.file()["path"] == "one.py" and self.chat_path() == "one.py"
                assert "suggest a test" in self.drafts["one.py"]
                assert self.buffer.get_iter_at_offset(self.line_offsets[1]).has_tag(self.tags["target"])
                self.chats["one.py"] = [{"role": "assistant", "text": "Answer", "citations": [{"path": "two.py", "line": 1}]}]
                assert self.payload("chat", "one.py")["history"] == [{"role": "assistant", "text": "Answer"}]
                self.acceptance_file = "/fixture-plan.json"
                self.load_failed = True
                self.show_mode("Findings")
                assert "VAPT unknown" in panel_labels()
                assert "Findings unavailable until refresh succeeds." in panel_labels()
                self.loaded(dict(refreshed, revision="new"))
                assert self.acceptance_file == "/fixture-plan.json" and self.finding_filter == "All"
                assert not self.reviews and not self.read and not self.drafts
                self.clear_source()
                assert not self.data and not self.read and not self.drafts
                self.source.set_text("/fixture-direct")
                self.open_simulation()
                GLib.timeout_add(30, self.test_simulation, 0)
                return False
            except Exception as exc:
                import traceback
                traceback.print_exc()
                self.test_error = exc
            self.app.test_error = self.test_error
            self.app.quit()
            return False

        def test_simulation(self, phase):
            try:
                window = self.simulation_window
                assert window is not None
                if window.running:
                    return True
                if phase == 0:
                    assert window.state["revision"] == "test-simulation"
                    assert "30 simulated hours per agent" in window.duration.get_text()
                    assert simulation_payload("simulation_run", "/fixture-direct", window.state["revision"],
                                              window.state["plan"])["revision"] == "test-simulation"
                    window.add_row("personas")
                    assert simulation_plan_error(window.state["plan"])
                    window.state["plan"]["personas"][1] = {"name": "Customer", "goal": "Another goal."}
                    assert simulation_plan_error(window.state["plan"])
                    window.remove_row("personas", 1)
                    assert not simulation_plan_error(window.state["plan"])
                    window.request("simulation_run")
                    GLib.timeout_add(30, self.test_simulation, 1)
                    return False
                assert window.page == "results"
                assert window.state["report"]["completed"] == 3
                assert not window.can_jump({"path": "one.py", "line": 1})
                window.show_page("plan")
                window.state["plan"]["minutes"] = 4
                assert window.state["report_plan"]["minutes"] == 3
                window.close_window()
                self.open_simulation()
                assert self.simulation_window.state["plan"]["minutes"] == 4
                self.source.set_text("/fixture-other")
                assert self.simulation is None and self.simulation_window is None
                assert not self.data
                print("GTK self-test passed")
            except Exception as exc:
                import traceback
                traceback.print_exc()
                self.app.test_error = exc
            self.app.quit()
            return False

    class SimulationWindow(Gtk.Window):
        def __init__(self, owner, state):
            super().__init__(title="Simulate", transient_for=owner, modal=True)
            self.set_default_size(760, 680)
            self.set_size_request(540, 420)
            self.owner = owner
            self.state = state
            self.process = None
            self.epoch = 0
            self.running = False
            self.page = "plan"
            self.outcome = 0
            self.message_text = ""
            self.started = 0
            self.plan_failed = False
            self.connect("close-request", self.close_requested)
            self.root = owner.pad(owner.box(True, 12), 16)
            self.set_child(self.root)
            self.title_label = owner.label("Simulation", "title-2", True)
            self.root.append(self.title_label)
            self.subtitle = owner.label("", "dim-label", True)
            self.root.append(self.subtitle)
            self.content = owner.box(True, 12)
            self.scroll = owner.scroll(self.content)
            self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            self.root.append(self.scroll)
            self.disclosure = owner.label(
                "Suggest and Run send code and the current plan to the configured AOPS operator.", "dim-label", True)
            self.root.append(self.disclosure)
            self.status = owner.label("", "dim-label", True)
            self.root.append(self.status)
            self.root.append(Gtk.Separator())
            self.footer = owner.box(spacing=8)
            self.root.append(self.footer)
            self.render()

        def close_requested(self, *_):
            if self.running:
                return True
            self.owner.simulation_window = None
            self.owner.update_controls()
            return False

        def close_window(self, *_):
            if not self.running:
                self.owner.simulation_window = None
                self.owner.update_controls()
                GLib.idle_add(self.destroy)

        def queue_render(self):
            def render_if_open():
                if self.owner.simulation_window is self:
                    self.render()
                return False
            GLib.idle_add(render_if_open)

        def stop(self, *_):
            if not self.running:
                return
            self.epoch += 1
            if self.process is not None:
                try:
                    self.process.terminate()
                except ProcessLookupError:
                    pass
            self.process = None
            self.running = False
            self.message_text = "Stopped. Your plan is still available."
            self.queue_render()

        def confirm(self, title, detail, action):
            dialog = Gtk.MessageDialog(transient_for=self, modal=True, text=title,
                                       secondary_text=detail, buttons=Gtk.ButtonsType.NONE)
            dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
            dialog.add_button("Confirm", Gtk.ResponseType.OK)
            def response(widget, result):
                widget.destroy()
                if result == Gtk.ResponseType.OK and not self.running:
                    action()
            dialog.connect("response", response)
            dialog.present()

        def dirty(self):
            return self.state["plan"] != self.state["generated"]

        def replace_plan(self, action):
            def perform():
                if action == "reset":
                    self.state["plan"] = deepcopy(self.state["generated"])
                    self.message_text = "Generated plan restored."
                    self.queue_render()
                else:
                    self.request(action)
            if self.dirty():
                self.confirm("Replace the current plan?", "Your edits will be replaced.", perform)
            else:
                perform()

        def request(self, action):
            if self.running:
                return
            plan = self.state["plan"]
            if action in ("simulation_run", "simulation_save", "simulation_suggest"):
                error = simulation_plan_error(plan)
                if error:
                    self.message_text = error
                    self.update_status()
                    return
            revision = self.state["revision"]
            if action == "simulation_plan":
                revision = None if self.plan_failed or plan else self.state["loaded_revision"]
            if action != "simulation_plan" and revision is None:
                self.message_text = "Load a plan first."
                self.update_status()
                return
            payload = simulation_payload(action, self.state["source"], revision,
                                         plan if action in ("simulation_run", "simulation_save",
                                                            "simulation_suggest") else None)
            self.epoch += 1
            epoch = self.epoch
            timeout = plan["minutes"] * 60 + 90 if action == "simulation_run" else 300
            process = None
            try:
                if not self_test:
                    process = subprocess.Popen([python, "-I", "-B", backend], stdin=subprocess.PIPE,
                                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except OSError as exc:
                self.message_text = str(exc)
                self.update_status()
                return
            self.process = process
            self.running = True
            self.started = time.monotonic()
            self.message_text = "Simulation running" if action == "simulation_run" else "Working"
            self.queue_render()
            def tick():
                if not self.running or self.epoch != epoch:
                    return False
                self.update_status()
                return True
            GLib.timeout_add_seconds(1, tick)
            def worker():
                try:
                    result = (self.fixture(payload) if self_test
                              else communicate_request(process, payload, timeout))
                    error = None
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    result, error = None, str(exc)
                def finish():
                    if self.epoch != epoch or self.owner.simulation_window is not self:
                        return False
                    self.process = None
                    self.running = False
                    try:
                        if error:
                            raise ValueError(error)
                        self.accept(action, result, payload.get("plan"))
                    except (ValueError, TypeError, KeyError, IndexError):
                        if action == "simulation_plan":
                            self.plan_failed = True
                        self.message_text = error or "The backend returned an invalid simulation response."
                    self.render()
                    return False
                GLib.idle_add(finish)
            threading.Thread(target=worker, daemon=True).start()

        def fixture(self, payload):
            plan = {"agents": 4, "minutes": 3, "ratio": 600,
                    "personas": [{"name": "Customer", "goal": "Place an order."}],
                    "scenarios": [{"name": "Checkout", "goal": "Pay for an order."}]}
            simulation = {"revision": "test-simulation", "title": "Test orders",
                          "scope": "Before and after", "comparison": True, "saved": False,
                          "plan": payload.get("plan", plan)}
            if payload["action"] == "simulation_run":
                simulation["report"] = {
                    "agents": 4, "completed": 3, "expected": 4, "elapsed_seconds": 4.6,
                    "gaps": ["One agent did not finish."],
                    "journeys": [{"agent": 1, "persona": "Customer", "scenario": "Checkout",
                                  "steps": ["Pay for an order."], "before": "Total matches.",
                                  "after": "Receipt is empty.", "issue": "Empty receipt.",
                                  "benefit": "Payment completes.", "test": "Check receipt.",
                                  "path": "one.py", "line": 1, "severity": "Blocker"}]}
            return {"simulation": simulation}

        def accept(self, action, result, submitted):
            simulation = result["simulation"]
            revision = simulation["revision"]
            plan = simulation["plan"]
            if not isinstance(revision, str) or not revision or simulation_plan_error(plan):
                raise ValueError("Invalid simulation")
            if action != "simulation_plan" and self.state["revision"] != revision:
                raise ValueError("Source changed")
            report = simulation.get("report")
            if action == "simulation_run" and not isinstance(report, dict):
                raise ValueError("Invalid report")
            self.state.update(revision=revision, title=simulation.get("title", "Simulation"),
                              scope=simulation.get("scope", ""), comparison=bool(simulation.get("comparison")),
                              saved=bool(simulation.get("saved")))
            if action == "simulation_plan":
                if self.state.get("report_revision") != revision:
                    self.state["report"] = None
                self.state["generated"] = deepcopy(plan)
                self.state["plan"] = deepcopy(plan)
                self.plan_failed = False
            elif action == "simulation_global":
                self.state["plan"] = deepcopy(plan)
            elif action == "simulation_suggest":
                updated = deepcopy(submitted)
                for field in ("personas", "scenarios"):
                    updated[field] = deepcopy(plan[field])
                self.state["plan"] = updated
            elif action == "simulation_run":
                self.state["report"] = deepcopy(report)
                self.state["report_plan"] = deepcopy(submitted)
                self.state["report_revision"] = revision
                self.state["report_comparison"] = self.state["comparison"]
                self.page = "results"
                self.outcome = 0
            self.message_text = {"simulation_save": "Private global template saved.",
                                 "simulation_forget": "Built-in global defaults restored."}.get(action, "")

        def update_status(self):
            text = self.message_text
            if self.page == "plan" and self.state["plan"] and not self.running:
                error = simulation_plan_error(self.state["plan"])
                if error:
                    text = error
            if self.running:
                text += f" · {int(time.monotonic() - self.started)}s elapsed"
            self.status.set_text(text)
            self.status.set_visible(bool(text))

        def render(self):
            owner = self.owner
            owner.clear_box(self.content)
            owner.clear_box(self.footer)
            self.title_label.set_text(self.state.get("title", "Simulation"))
            self.subtitle.set_text(self.state.get("scope", "Configure a simulation for this source."))
            self.disclosure.set_visible(self.page == "plan" and bool(self.state["plan"]) and not self.running)
            self.update_status()
            if self.running:
                spinner = Gtk.Spinner()
                spinner.start()
                self.content.append(spinner)
                self.footer.append(owner.button("Stop", self.stop))
                return
            if not self.state["plan"]:
                self.content.append(owner.label("The plan could not be loaded. Retry to generate a local plan.", wrap=True))
                self.footer.append(owner.button("Close", self.close_window))
                self.footer.append(owner.button("Retry", lambda *_: self.request("simulation_plan")))
                return
            if self.page == "results":
                self.render_results()
                return
            self.render_plan()

        def render_plan(self):
            owner = self.owner
            plan = self.state["plan"]
            heading = owner.box(spacing=8)
            title = owner.label("Run settings", "heading")
            title.set_hexpand(True)
            heading.append(title)
            self.suggest_button = owner.button("Suggest personas and scenarios", lambda *_: self.confirm(
                "Replace personas and scenarios?", "The operator receives code and your current plan. Timing stays the same.",
                lambda: self.request("simulation_suggest")))
            heading.append(self.suggest_button)
            self.content.append(heading)
            settings = owner.box(spacing=12)
            self.content.append(settings)
            self.duration = owner.label("", "heading", True)
            for field, label, limit in (("agents", "Agents", 16), ("minutes", "Real minutes", 60),
                                        ("ratio", "Time ratio", 1440)):
                column = owner.box(True, 4)
                settings.append(column)
                heading = owner.box(spacing=4)
                heading.set_size_request(-1, 34)
                heading.append(owner.label(label + (" (×)" if field == "ratio" else "")))
                column.append(heading)
                if field == "ratio":
                    info = owner.button("About the time ratio", self.ratio_info, "dialog-information-symbolic")
                    info.update_property([Gtk.AccessibleProperty.LABEL], ["About the time ratio"])
                    heading.append(info)
                spin = Gtk.SpinButton.new_with_range(1, limit, 1)
                spin.update_property([Gtk.AccessibleProperty.LABEL], [label])
                spin.set_value(plan[field])
                spin.set_numeric(True)
                spin.connect("value-changed", self.setting_changed, field)
                column.append(spin)
            self.content.append(self.duration)
            self.update_duration()
            self.content.append(owner.label(
                "Agents share one time limit. Up to two run at once. Extra agents repeat journeys independently "
                "and may increase cost. The run can finish early.", "dim-label", True))
            for field, title in (("personas", "Personas"), ("scenarios", "Scenarios")):
                self.content.append(Gtk.Separator())
                self.content.append(owner.label(title, "heading"))
                for index, row in enumerate(plan[field]):
                    group = owner.box(True, 4)
                    self.content.append(group)
                    top = owner.box(spacing=6)
                    group.append(top)
                    name = Gtk.Entry(placeholder_text="Name")
                    name.set_max_length(64)
                    name.set_text(row["name"])
                    name.set_hexpand(True)
                    name.connect("changed", self.text_changed, field, index, "name")
                    top.append(name)
                    remove = owner.button("Remove", lambda _, f=field, i=index: self.remove_row(f, i))
                    remove.set_sensitive(len(plan[field]) > 1)
                    top.append(remove)
                    goal = Gtk.Entry(placeholder_text="Goal")
                    goal.set_max_length(240)
                    goal.set_text(row["goal"])
                    goal.connect("changed", self.text_changed, field, index, "goal")
                    group.append(goal)
                add = owner.button("Add " + ("persona" if field == "personas" else "scenario"),
                                   lambda _, f=field: self.add_row(f))
                add.set_sensitive(len(plan[field]) < 8)
                self.content.append(add)
            self.content.append(Gtk.Separator())
            self.content.append(owner.label("Plan options", "heading"))
            options = owner.box(spacing=6)
            self.content.append(options)
            options.append(owner.button("Reset generated plan", lambda *_: self.replace_plan("reset")))
            options.append(owner.button("Load global defaults", lambda *_: self.replace_plan("simulation_global")))
            self.content.append(owner.button("Refresh generated plan", lambda *_: self.replace_plan("simulation_plan")))
            self.save_button = owner.button("Save global defaults", lambda *_: self.request("simulation_save"))
            self.content.append(self.save_button)
            self.content.append(owner.label("Saving stores edited text privately on this machine for use across projects.", "dim-label", True))
            if self.state["saved"]:
                self.content.append(owner.button("Forget saved defaults", lambda *_: self.confirm(
                    "Forget saved global defaults?", "Restore the built-in defaults for all projects.",
                    lambda: self.request("simulation_forget"))))
            self.footer.append(owner.button("Close", self.close_window))
            if self.state["report"] is not None:
                self.footer.append(owner.button("Last results", lambda *_: self.show_page("results")))
            spacer = Gtk.Box()
            spacer.set_hexpand(True)
            self.footer.append(spacer)
            self.run_button = owner.button("Run simulation", lambda *_: self.request("simulation_run"))
            self.run_button.add_css_class("suggested-action")
            self.footer.append(self.run_button)
            self.validate()

        def ratio_info(self, *_):
            dialog = Gtk.MessageDialog(transient_for=self, modal=True, text="Time ratio",
                secondary_text="A higher ratio covers more simulated time and skips detail. A lower ratio explores fewer interactions in more detail. Model speed stays the same.",
                buttons=Gtk.ButtonsType.OK)
            dialog.connect("response", lambda widget, _: widget.destroy())
            dialog.present()

        def setting_changed(self, spin, field):
            self.state["plan"][field] = spin.get_value_as_int()
            self.message_text = ""
            self.update_duration()
            self.validate()

        def text_changed(self, entry, field, index, key):
            self.state["plan"][field][index][key] = entry.get_text()
            self.message_text = ""
            self.validate()

        def update_duration(self):
            plan = self.state["plan"]
            hours = plan["minutes"] * plan["ratio"] / 60
            count = max(plan["agents"], len(plan["personas"]) * len(plan["scenarios"]))
            self.duration.set_text(f"{hours:g} simulated hours per agent · {count} journeys")

        def validate(self):
            error = simulation_plan_error(self.state["plan"])
            self.run_button.set_sensitive(not error)
            self.save_button.set_sensitive(not error)
            self.suggest_button.set_sensitive(not error)
            self.update_status()

        def add_row(self, field):
            if len(self.state["plan"][field]) < 8:
                self.state["plan"][field].append({"name": "", "goal": ""})
                self.queue_render()

        def remove_row(self, field, index):
            if len(self.state["plan"][field]) > 1:
                del self.state["plan"][field][index]
                self.queue_render()

        def show_page(self, page):
            self.page = page
            self.message_text = ""
            self.queue_render()
            self.scroll.get_vadjustment().set_value(0)

        def can_jump(self, journey):
            line = journey.get("line")
            return (type(line) is int and line > 0 and bool(journey.get("path"))
                    and self.owner.source_is_current() and not self.owner.load_failed
                    and self.owner.data["source"] == self.state["source"]
                    and self.owner.data["revision"] == self.state["revision"]
                    and any(f["path"] == journey["path"] and any(
                        new == line for _, new, _, _ in diff_rows(f.get("patch", "")))
                            for f in self.owner.data["files"]))

        def jump_to(self, journey):
            if self.can_jump(journey):
                self.close_window()
                self.owner.jump(journey)

        def filter_journeys(self, button, index):
            if self.outcome == index:
                button.set_active(True)
            else:
                self.outcome = index
                self.queue_render()

        def render_results(self):
            owner = self.owner
            report = self.state["report"]
            self.content.append(owner.label("AI predictions from code", "heading"))
            if not report:
                self.content.append(owner.label("No results yet.", wrap=True))
            else:
                journeys = report.get("journeys", [])
                comparison = self.state.get("report_comparison", False)
                if self.state["report_plan"] != self.state["plan"]:
                    self.content.append(owner.label("These results use earlier settings. Run again to apply your edits.", "warning", True))
                plan = self.state["report_plan"]
                self.content.append(owner.label(
                    f"{plan['agents']} agents · {plan['minutes']} min limit · {plan['ratio']}× time ratio",
                    "dim-label", True))
                self.content.append(owner.label(
                    f"{report.get('completed', 0)}/{report.get('expected', 0)} journeys completed · "
                    f"{report.get('elapsed_seconds', 0)}s elapsed", "dim-label", True))
                gaps = report.get("gaps", [])
                if gaps or report.get("completed", 0) < report.get("expected", 0):
                    self.content.append(owner.label("Partial coverage", "warning"))
                    for gap in gaps:
                        self.content.append(owner.label(str(gap), wrap=True))
                categories = [
                    ("All", journeys),
                    ("Possible issues", [j for j in journeys if j.get("issue")]),
                    ("Benefits" if comparison else "Strengths", [j for j in journeys if j.get("benefit")]),
                    ("Neither", [j for j in journeys if not j.get("issue") and not j.get("benefit")]),
                ]
                self.content.append(owner.label("Filter journeys by predicted outcome", "heading"))
                filters = owner.box(spacing=0)
                filters.add_css_class("linked")
                self.content.append(filters)
                for index, (title, matches) in enumerate(categories):
                    button = Gtk.ToggleButton(label=f"{title} ({len(matches)})")
                    button.set_active(self.outcome == index)
                    button.connect("clicked", self.filter_journeys, index)
                    filters.append(button)
                selected = categories[self.outcome][1]
                if not selected:
                    self.content.append(owner.label("No journeys match this filter." if journeys else
                        "No supported journeys. Check the gaps above and retry.", "dim-label", True))
                for journey in selected:
                    self.content.append(Gtk.Separator())
                    self.content.append(owner.label(
                        f"Agent {journey.get('agent', '')} · {journey.get('persona', '')} · {journey.get('scenario', '')}",
                        "heading", True))
                    for label, field in (("Possible issue", "issue"), ("Benefit" if comparison else "Strength", "benefit")):
                        if journey.get(field):
                            self.content.append(owner.label(label, "heading"))
                            self.content.append(owner.label(journey[field], wrap=True))
                    for step in journey.get("steps", []):
                        self.content.append(owner.label("• " + step, wrap=True))
                    for label, field in ((("Before" if comparison else "Current behavior"), "before"),
                                         (("After" if comparison else "Current behavior"), "after"),
                                         ("Suggested test", "test")):
                        if journey.get(field):
                            self.content.append(owner.label(label, "heading"))
                            self.content.append(owner.label(journey[field], wrap=True))
                    path, line = journey.get("path"), journey.get("line")
                    if path:
                        reference = f"{path}:{line}" if type(line) is int and line > 0 else path
                        if self.can_jump(journey):
                            self.content.append(owner.button(reference, lambda _, j=journey: self.jump_to(j)))
                        else:
                            self.content.append(owner.label(reference, "dim-label", True))
                    if journey.get("severity"):
                        self.content.append(owner.label(journey["severity"], "dim-label", True))
            self.footer.append(owner.button("Close", self.close_window))
            self.footer.append(owner.button("Edit plan", lambda *_: self.show_page("plan")))

    class App(Gtk.Application):
        def __init__(self):
            super().__init__(application_id="org.aops.Review", flags=Gio.ApplicationFlags.NON_UNIQUE)
            self.test_error = None

        def do_activate(self):
            window = self.props.active_window
            if not window:
                css = Gtk.CssProvider()
                css.load_from_data(
                    b".add-count { color: #37945b; } .remove-count { color: #d2545e; }"
                    b".notice { padding: 6px 0; }"
                    b"button.finding-filter { padding-left: 5px; padding-right: 5px; }"
                )
                Gtk.StyleContext.add_provider_for_display(
                    Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
                window = ReviewWindow(self)
            window.present()
            for key, action_name, callback in (
                ("<Control>r", "refresh", window.refresh),
                ("<Control>l", "source", lambda *_: window.source.grab_focus()),
                ("<Control>f", "find", window.open_search),
                ("<Control>i", "inspector", window.toggle_inspector),
                ("<Control><Shift>r", "review", window.review),
                ("<Alt>Left", "previous-file", lambda *_: window.go(window.index - 1)),
                ("<Alt>Right", "next-file", lambda *_: window.go(window.index + 1)),
                ("<Control><Shift>m", "mark-read", window.mark_read),
                ("<Alt>1", "findings", lambda *_: window.show_mode("Findings")),
                ("<Alt>2", "walkthrough", lambda *_: window.show_mode("Walkthrough")),
                ("<Alt>3", "chat", lambda *_: window.show_mode("Chat")),
            ):
                if not self.lookup_action(action_name):
                    action = Gio.SimpleAction.new(action_name, None)
                    action.connect("activate", callback)
                    self.add_action(action)
                    accelerators = [key, "<Meta>f", "<Super>f"] if action_name == "find" else [key]
                    self.set_accels_for_action("app." + action_name, accelerators)

    app = App()
    status = app.run([sys.argv[0]])
    return 1 if app.test_error else status


if __name__ == "__main__":
    sys.exit(main())
