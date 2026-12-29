"""Offline checks for explicit patches and pinned deliverables. No project code runs."""

import io
import re
import tokenize
from pathlib import PurePosixPath

_MESSAGES = {
    "SEC01": "Remove the sensitive file or credential and rotate any exposed credential.",
    "SEC02": "Enable TLS certificate verification.",
    "SEC03": "Enable cookie security flags in the application configuration.",
    "SEC04": "Replace write-all with the minimum required workflow permissions.",
}
_PRIVATE = re.compile(
    r"(?:^|/)(?:\.env(?:\.[^/]+)?|id_(?:rsa|dsa|ecdsa|ed25519)(?:\.pub)?|"
    r"credentials(?:\.[^/]+)?|\.npmrc|\.pypirc)(?:$|/)|\.(?:pem|key|p12|pfx)$", re.I
)
_MATERIAL = re.compile(
    r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|"
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|(?:gh[pousr]_|github_pat_|sk-proj-)[\w-]{20,}|"
    r"\bxox[baprs]-[A-Za-z0-9-]{15,}\b"
)
_ASSIGN = re.compile(
    r"""(?i)(?:\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|password|secret[_-]?key)\b|"""
    r"""["'](?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|password|secret[_-]?key)["'])"""
    r"""\s*[:=]\s*["']([^"'\s]{12,})["']"""
)
_BARE_ASSIGN = re.compile(
    r"(?i)\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|password|secret[_-]?key)"
    r"\s*[:=]\s*([A-Za-z0-9_+/=-]{12,})\s*(?:#.*)?$"
)
_PLACEHOLDER = re.compile(r"(?i)^(?:\$|\{|<|your|example|placeholder|changeme|test|dummy|replace|none)")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_TLS = re.compile(r"\b(?:verify\s*=\s*False\b|rejectUnauthorized['\"]?\s*:\s*false\b|"
                  r"NODE_TLS_REJECT_UNAUTHORIZED\s*[:=]\s*['\"]?0\b)")
_COOKIE = re.compile(r"\b(?:[A-Z_]*COOKIE_(?:SECURE|HTTPONLY)|cookie(?:Secure|HttpOnly)|"
                     r"secure|httpOnly)['\"]?\]?\s*[:=]\s*(?:False|false)\b")
_CODE_PART = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\#.*|//.*''')
_JS_PART = re.compile(
    r'"(?:\\.|[^"\\\r\n])*"|\'(?:\\.|[^\'\\\r\n])*\'|//[^\n]*|/\*.*?\*/'
    # At an expression boundary a slash can start a regex. Consume escapes
    # and character classes together so braces inside it never end a template.
    r'|(?P<regex>(?<=[({\[=,:;!?&|])\s*/(?![/*])(?:\\[^\r\n]|\[(?:\\[^\r\n]|[^\]\\\r\n])*\]|[^/\\\[\r\n])+/)'
    r'|/(?:\\.|[^/`\\\n])*`(?:\\.|[^/\\\n])*/|[`{}]', re.S
)
_TEMPLATE_PART = re.compile(r"\\.|\$\{|`", re.S)


def _code_line(line):
    def mask(match):
        part = match[0]
        if part.startswith(("#", "//")):
            return ""
        # Keep quoted configuration keys and the TLS environment value.
        if (line[match.end():].lstrip().startswith((":", "]"))
                or part in ("'0'", '"0"', "'write-all'", '"write-all"')):
            return part
        return " " * len(part)
    return _CODE_PART.sub(mask, line)


def _credential(text):
    return bool(_MATERIAL.search(text)
                or any(not _PLACEHOLDER.match(m[1]) for m in _ASSIGN.finditer(text))
                or any(re.search(r"[A-Za-z]", m[1]) and re.search(r"\d", m[1])
                       and not _PLACEHOLDER.match(m[1])
                       for line in text.splitlines() for m in _BARE_ASSIGN.finditer(line)))


def sensitive(path: str, text: str) -> bool:
    """Check file names and credential material without returning it."""
    return bool(_PRIVATE.search(path) or _credential(path) or _credential(text))


def _finding(code, path, line):
    # A filename can itself contain a credential.
    safe_path = path if path.isprintable() and not sensitive(path, "") else "[hidden]"
    return dict(code=code, path=safe_path, line=line, message=_MESSAGES[code])


def _active_code(path, line, in_cookie=False):
    suffix = PurePosixPath(path).suffix.lower()
    if suffix not in {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".json", ".yaml", ".yml", ".toml"}:
        return []
    code = _code_line(line).strip()
    if not code or code.startswith(("#", "//", "/*", "*")):
        return []
    found = []
    if suffix in {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"} and _TLS.search(code):
        found.append("SEC02")
    # Require a cookie setting or a cookie configuration file for generic flag names.
    cookie_context = in_cookie or "cookie" in path.lower() or "cookie" in code.lower()
    if cookie_context and _COOKIE.search(code):
        found.append("SEC03")
    if path.startswith(".github/workflows/") and suffix in {".yaml", ".yml"} and re.match(
        r"permissions\s*:\s*['\"]?write-all['\"]?\s*$", code
    ):
        found.append("SEC04")
    return found


def _js_code(text):
    # Track template text and interpolation braces separately. Keep line breaks
    # and code inside interpolations so findings retain their original lines.
    masked = list(text)
    pending = []
    stack = []
    pos = 0

    def hide(start, end):
        for i in range(start, end):
            if text[i] != "\n":
                masked[i] = " "

    while pos < len(text):
        if stack and stack[-1] is None:
            part = _TEMPLATE_PART.search(text, pos)
            if not part:
                break
            pending.append((pos, part.end()))
            if part[0] == "`":
                stack.pop()
                if not stack:
                    # A partial hunk must not hide active settings after its last open quote.
                    for start, end in pending:
                        hide(start, end)
                    pending.clear()
            elif part[0] == "${":
                stack.append(0)
        else:
            part = _JS_PART.search(text, pos)
            if not part:
                break
            value = part[0]
            if value == "`":
                pending.append(part.span())
                stack.append(None)
            elif value.startswith(("//", "/*")):
                hide(part.start(), part.end())
            elif value.startswith("/") and part.lastgroup != "regex":
                break  # A possible regex literal makes the backtick ambiguous.
            elif stack and value == "{":
                stack[-1] += 1
            elif stack and value == "}":
                if stack[-1] == 0:
                    pending.append(part.span())
                    stack.pop()
                else:
                    stack[-1] -= 1
        pos = part.end()
    return "".join(masked)


def _code_lines(path, text):
    lines = text.splitlines()
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
        return _js_code(text).splitlines()
    if suffix == ".py":
        # Multiline strings are documentation or data, not active settings.
        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
        except (tokenize.TokenError, IndentationError, SyntaxError):
            return lines
        for token in tokens:
            if token.type != tokenize.STRING or token.start[0] == token.end[0]:
                continue
            first, start = token.start
            last, end = token.end
            lines[first - 1] = lines[first - 1][:start]
            for number in range(first, last - 1):
                lines[number] = ""
            lines[last - 1] = " " * end + lines[last - 1][end:]
    return lines


def _code_findings(path, lines):
    cookie_indent = None
    for number, line in enumerate(lines, 1):
        code = _code_line(line)
        if not code.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if cookie_indent is not None and indent <= cookie_indent:
            cookie_indent = None
        for code_name in _active_code(path, line, cookie_indent is not None):
            yield number, code_name
        if re.search(r"""\bcookie['\"]?\s*:\s*\{?\s*$""", code, re.I):
            cookie_indent = indent


def _report(checked, total, findings):
    status = "blocked" if findings else "passed" if total and checked == total else "incomplete"
    return dict(status=status, checked=checked, total=total, findings=findings)


def _patch_lines(patch):
    hunks = []
    expected = None
    old = new = line = 0
    valid = True
    for part in patch.splitlines():
        hunk = _HUNK.match(part)
        if hunk:
            if expected is not None and (old, new) != expected:
                valid = False
            expected = (int(hunk[2] or 1), int(hunk[4] or 1))
            line, old, new = int(hunk[3]), 0, 0
            hunks.append([])
        elif expected is None:
            valid = False
        elif part.startswith("+"):
            hunks[-1].append((line, part[1:], True))
            line += 1
            new += 1
        elif part.startswith("-"):
            old += 1
        elif part.startswith(" "):
            hunks[-1].append((line, part[1:], False))
            old += 1
            new += 1
            line += 1
        elif part != r"\ No newline at end of file":
            valid = False
    return hunks, valid and expected is not None and (old, new) == expected


def inspect_patches(files: list[dict]) -> dict:
    """Inspect added lines of available Git patches. Hidden patches cannot pass."""
    findings, checked = [], 0
    for row in files:
        if not isinstance(row, dict):
            continue
        path, patch = row.get("path"), row.get("patch")
        if not isinstance(path, str) or not path:
            continue
        if row.get("status") == "hidden":
            findings.append(_finding("SEC01", path, 0))
            continue
        if sensitive(path, ""):
            findings.append(_finding("SEC01", path, 0))
        if not isinstance(patch, str) or not patch:
            continue
        hunks, valid = _patch_lines(patch)
        for hunk in hunks:
            for line, content, added in hunk:
                if added and sensitive("", content):
                    findings.append(_finding("SEC01", path, line))
            # Context determines whether an added setting belongs to a cookie block.
            text = "\n".join(content for _, content, _ in hunk)
            for offset, code in _code_findings(path, _code_lines(path, text)):
                line, _, added = hunk[offset - 1]
                if added:
                    findings.append(_finding(code, path, line))
        if valid:
            checked += 1
    return _report(checked, len(files), findings)


def inspect_release(files: dict[str, bytes]) -> dict:
    """Inspect only the supplied deliverable bytes. Nontext inputs cannot pass."""
    findings, checked = [], 0
    for path, content in files.items():
        if not isinstance(path, str) or not path or not isinstance(content, bytes):
            continue
        if sensitive(path, ""):
            findings.append(_finding("SEC01", path, 0))
        try:
            if b"\0" in content:
                continue
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            continue
        checked += 1
        # Credential checks include comments and strings.
        for number, line in enumerate(text.splitlines(), 1):
            if sensitive("", line):
                findings.append(_finding("SEC01", path, number))
        for number, code in _code_findings(path, _code_lines(path, text)):
            findings.append(_finding(code, path, number))
    return _report(checked, len(files), findings)
