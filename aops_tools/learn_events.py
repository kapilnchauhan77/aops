"""Pure classifiers for the opt-in project learning feature.

The caller loads this file with runpy and calls request(), task() or tool().
Each function takes one value and returns a fixed label string or None. None
means no clear match, malformed input or a refusal. Nothing here reads files,
the environment or the network, logs, dispatches work or keeps state. A label
is advisory. It never authorizes an action and carries no input text.
"""
import re
import shlex
import unicodedata

REQUEST_MAX = 600
TASK_MAX = 4000
COMMAND_MAX = 300
OUTPUT_MAX = 1_000_000

# Words that stop request() and tool() outright, even as a mention.
_OFFENSIVE_WORDS = (r"exploit\w*|pen-?test\w*|penetration|brute-?force|ddos|attack\w*|hack\w*"
                    r"|malware|phishing|nmap|sqlmap|metasploit|nikto|burp|fuzz\w*|offensive"
                    r"|red-?team\w*|port[\s-]?scan\w*|vulnerability\s+scan\w*")
_OFFENSIVE = re.compile(r"\b(?:" + _OFFENSIVE_WORDS + r")\b")
_UNSAFE = re.compile(
    r"\b(?:" + _OFFENSIVE_WORDS + r"|secrets?|credentials?|passwords?|passwd|tokens?"
    r"|api[ _-]?keys?|private[ _-]?keys?|ssh|cookies?|keychain|env\s+vars?"
    r"|publish\w*|deploy\w*|ship\w*|release\w*|push\w*|merge\w*|upload\w*"
    r"|send\w*|e-?mail\w*|tweet|announce\w*|share\w*|delete\w*|sudo|chmod|kill"
    r"|curl|wget|download\w*|install\w*|clone)\b|\bpost\b(?!-)|(?<!\w)\.env\b"
    r"|https?://|www\.|\$\(|&&|\|\||\s\|\s|rm\s+-rf")
_EXAMPLE = re.compile(
    r"(?<!\w)(?:e\.g\.?|i\.e\.?|for\s+(?:example|instance)|such\s+as|suppose"
    r"|imagine|hypothetical\w*|quote[ds]?|sample\s+prompt|template)(?!\w)")
_COND = re.compile(r"\b(?:if|unless|whether|in\s+case|suppose|assuming|might)\b")
_NEG = re.compile(
    r"\b(?:not|no|never|none|nothing|without|stop|skip|avoid|ignore|instead"
    r"|rather|refrain|nor|neither|cannot|unnecessary)\b|n't\b")
_MODAL = re.compile(
    r"^(?:(?:ok|okay|hey|hi|so|and|now|then|also|great|thanks)[,\s]+)*"
    r"(?:can|could|would|will)\s+you\b")
_LEAD = re.compile(
    r"^(?:(?:ok|okay|great|nice|good|cool|right|now|so|next|actually|hey|hi|well"
    r"|yes|yep|sure|alright|just)\s+)*"
    r"(?:(?:can|could|would|will)\s+you\s+(?:(?:now|just)\s+)?"
    r"|i\s+(?:want|need)\s+(?:you\s+)?to\s+|we\s+need\s+to\s+|help\s+me\s+"
    r"|i(?:'d|\s+would)\s+like\s+(?:you\s+)?to\s+|let'?s\s+)?")
_POLITE = re.compile(r"\b(?:please|pls|kindly|thanks|thank\s+you)\b")
_CLAUSE = re.compile(r"[,;.!?]+|\b(?:and|then|but|also|so|because)\b")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")

_REVIEWER = r"(?:review\w*|code[- ]review|prashanth(?:'s)?|bnprashanth(?:'s)?)"
_FIX = r"(?:fix|address|resolve|apply|handle|implement|incorporate)"
_DET = r"(?:(?:all|the|these|those|every|each|any|my|his|their|open|remaining|outstanding|new|latest)\s+)*"
_FLAGGED = (r"(?:flagged|raised|found|reported|noted|listed|from|by)\s+(?:by\s+)?(?:the\s+)?"
            r"(?:prashanth|bnprashanth|reviewer|review)\b(?!\s+(?:page|screen|tab|form|panel|dialog|button))")
_A = r"(?:a|an|the|some|another|new|fresh|quick|full-page|full\s+page)\s+"
_ACTIONS = [(name, re.compile("|".join(parts))) for name, parts in (
    ("browser", [
        r"(?:run|do|perform|try|start|use)\s+(?:(?:a|an|the|some|another|your)\s+)*"
        r"(?:playwright|browser)(?:\s+(?:interaction|ui|e2e|end-to-end|smoke))*"
        r"\s+(?:checks?|tests?|session|run|pass|walkthrough)\b",
        r"(?:check|verify|test|exercise|try|click\s+through|walk\s+through|interact\s+with)\b"
        r".{0,60}?\b(?:with|using|via|in|through)\s+(?:the\s+|a\s+)?(?:playwright|real\s+browser|browser)\b",
        r"use\s+playwright\s+to\s+(?:check|verify|test|click|interact|exercise|try)\b",
        r"playwright\s+(?:interaction\s+)?(?:checks?|tests?|pass)\b"]),
    ("screenshot", [
        r"(?:take|capture|grab|get|give|show|make)\s+(?:me\s+)?(?:" + _A + r")*screenshots?\b",
        r"screenshot\s+(?:it|this|that|the\s+\w+|of)\b",
        r"i\s+(?:want|need)\s+(?:a|an|the|some)\s+screenshots?\b"]),
    ("test", [
        r"(?:run|rerun|re-run|execute)\s+(?:(?:the|those|these|your|my|a|some|any)\s+)?"
        r"(?:(?:targeted|relevant|affected|changed|related|focused|new|failing|unit|local"
        r"|specific|regression|quick|fast)\s+)*"
        r"(?:tests?|specs?|test\s+(?:suite|files?|cases?)|pytest|unittest|vitest|jest|mocha)\b",
        r"re-?test\b", r"test\s+(?:it|this|that)\s+(?:again|once\s+more)\b"]),
    ("fix-findings", [
        _FIX + r"\s+" + _DET + r"(?:" + _REVIEWER + r"\s+)?findings?\b",
        _FIX + r"\s+" + _DET + _REVIEWER
        + r"\s+(?:improvements?|comments?|feedback|suggestions?|issues?|points?|items?)\b",
        _FIX + r"\s+" + _DET
        + r"(?:improvements?|comments?|feedback|suggestions?|issues?|findings?)\b.{0,40}?\b" + _FLAGGED]),
    ("explain-deeper", [
        r"(?:explain|describe|elaborate|expand)\b.{0,80}?\b(?:in\s+(?:more\s+)?(?:depth|detail)"
        r"|more\s+(?:deeply|detail|depth)|deeper|further|thoroughly)\b",
        r"(?:delve|dive|dig|go|look)\s+(?:deeper|further|into\s+(?:more\s+)?(?:depth|detail))\b",
        r"explain\s+(?:to\s+me\s+)?(?:exactly\s+)?why\b", r"explain\s+the\s+(?:reason|cause)\b",
        r"(?:walk|take)\s+(?:me\s+)?through\b.{0,60}?\bexample\b",
        r"(?:show|give)\s+(?:me\s+)?(?:a|an|the)\s+worked\s+example\b", r"tell\s+me\s+more\b"]),
)]

_MISSED = re.compile(
    r"(?<!\w)(?:the\s+)?(?:review(?:er)?|you|prashanth|aops|checks?|approval|tests?)\s+"
    r"(?:(?:has|have|had|also|still|completely|totally|just|both)\s+)*"
    r"(?:missed|misses|overlooked|(?:failed\s+to|didn'?t)\s+(?:catch|notice|flag|detect|find|spot))\s+"
    r"(?:something|this|that|it|one|another|a|an|the|some|my|our|these|those|several|two|three|\d+)\b"
    r"|(?<!\w)(?:this|that|it|these|those|the\s+\w+(?:\s+\w+)?)\s+(?:was|were|got|has\s+been|had\s+been)"
    r"\s+(?:missed|overlooked)\s+(?:in|by|during)\s+(?:the\s+|your\s+)?(?:review|approval|checks?|tests?)\b")
_BEFORE_NEG = re.compile(r"(?:\bnot|n't|\bnever|\bno|\bwithout)\W+(?:\w+\W+){0,3}$")
_APPROVED = re.compile(
    r"(?<!\w)(?:after\s+(?:the\s+|your\s+|you\s+|it\s+was\s+|it\s+got\s+)?"
    r"(?:approv(?:al|ed|ing)|lgtm|sign-?off|signed\s+off)"
    r"|you\s+(?:already\s+)?(?:approved|signed\s+off(?:\s+on)?)|(?:was|were|got|been|already)\s+approved"
    r"|lgtm|despite\s+(?:the\s+|your\s+)?approval)(?!\w)")
_DEFECT = re.compile(
    r"(?<!\w)(?:crash(?:es|ed|ing)?|broke|broken|breaks|fails|failed|failing|errors?|errored"
    r"|exceptions?|regress\w*|bugs?|wrong|incorrect|unexpected\w*|blank|empty|hangs?|hung|froze"
    r"|freez\w+|duplicat\w+|corrupt\w*|throws?|threw|not\s+working"
    r"|(?:does(?:n't|\s+not)|did(?:n't|\s+not)|do(?:n't|\s+not)|is(?:n't|\s+not)|are(?:n't|\s+not)"
    r"|won't|stopped|stops)\s+(?:work(?:ing)?|load(?:ing)?|render(?:ing)?|saving?|respond\w*|show(?:ing)?"
    r"|appear\w*|open\w*)|returns?\s+(?:wrong|nothing|null|none|an?\s+error|500|404))(?!\w)")


def _norm(text, limit):
    if not isinstance(text, str) or not 0 < len(text) <= limit:
        return None
    text = unicodedata.normalize("NFKC", text).translate(
        {0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"'}).lower()
    if any(unicodedata.category(c) in ("Cc", "Cf") and c not in "\n\t" for c in text):
        return None
    text = re.sub(r"[ \t]+", " ", text).strip()
    return text if text and len(text) <= limit else None


def _unquote(text):
    if text.count('"') % 2 or text.count("`") % 2 or re.search(r"(?m)^\s*>", text):
        return None
    text = re.sub(r'"[^"\n]*"|`[^`]*`', " ", text)
    return re.sub(r"(?<!\w)'[^'\n]*'(?!\w)", " ", text)


def _clauses(text, question_needs_modal):
    """Yield (clause body, was a question) for each clause of each sentence."""
    for sentence in _SENTENCE.split(text):
        asked = sentence.rstrip().endswith("?")
        if asked and question_needs_modal and not _MODAL.match(sentence):
            continue
        for clause in _CLAUSE.split(sentence):
            clause = re.sub(r"\s+", " ", _POLITE.sub(" ", clause)).strip()
            yield clause[_LEAD.match(clause).end():], asked


def _follow_up(text):
    if _COND.search(text) or _NEG.search(text):
        return set()
    return {name for body, _ in _clauses(text, True)
            for name, pattern in _ACTIONS if pattern.match(body)}


def _miss(text):
    if "?" in text or _COND.search(text) or re.search(r"\b(?:would|could|may)\b", text):
        return set()
    for found in _MISSED.finditer(text):
        if not _BEFORE_NEG.search(text[:found.start()]):
            return {"miss"}
    approved, defect = _APPROVED.search(text), _DEFECT.search(text)
    if approved and defect and len(text.split()) >= 5:
        rest = text[:approved.start()] + " " + text[approved.end():]
        rest = _DEFECT.sub(" ", rest)
        if not _NEG.search(rest) and not re.search(r"\b(?:fixed|resolved|now\s+works)\b", rest):
            return {"miss"}
    return set()


def request(text, after_approval=False):
    """Return one follow-up action name for a clear positive request, else None."""
    text = _norm(text, REQUEST_MAX)
    if text is None or _UNSAFE.search(text) or _EXAMPLE.search(text):
        return None
    text = _unquote(text)
    if text is None:
        return None
    if (after_approval and re.search(r"\bi (?:clicked|tapped|tried|ran|opened|entered|selected|saved)\b", text)
            and _miss("after approval " + text)):
        return "miss"
    found = _follow_up(text) | _miss(text)
    return next(iter(found)) if len(found) == 1 else None


_GAP = r"(?:(?!(?:about|for|on|of|from|in|to|with|that|which|and|or|by|into|using)\b)[\w'-]+\s+){0,3}"
_VERB = (r"(?:build|create|make|add|implement|write|design|develop|redesign|code|prototype"
         r"|scaffold|update|modify|fix|refactor)\s+(?:(?:a|an|the|this|that|new|our|my|some|another|me)\s+)*")
_FRONT = (r"(?:components?|buttons?|pages?|modals?|dialogs?|forms?|ui|screens?|layouts?|navbar|sidebar"
          r"|dashboards?|frontend|front-end|react|css|stylesheet|widgets?|tooltips?|dropdowns?|menus?"
          r"|toolbar|panel|banner)")
_BACK = (r"(?:apis?|endpoints?|routes?|handlers?|services?|databases?|db|migrations?|schemas?|workers?"
         r"|cron|queues?|webhooks?|servers?|backend|back-end|controllers?|middleware|cli|functions?"
         r"|modules?|class(?:es)?|librar(?:y|ies)|pipelines?|integrations?|parsers?|scripts?|jobs?)")
_FRONT_WORD, _BACK_WORD = (re.compile(r"\b" + words + r"\b") for words in (_FRONT, _BACK))
_TASKS = [(name, re.compile(pattern)) for name, pattern in (
    ("frontend-build", _VERB + _GAP + r"\b" + _FRONT + r"\b"),
    ("backend-build", _VERB + _GAP + r"\b" + _BACK + r"\b"),
    ("ui-check", r"(?:check|verify|inspect|test|compare|look\s+at|screenshot|audit|validate)\s+"
     r"(?:(?:the|this|my|our|that|these|those|a)\s+)*" + _GAP + r"\b(?:ui|ux|layout|design|page|screen"
     r"|styling|css|responsive\w*|visuals?|dashboard|modal|dialog|button|form|interface|frontend"
     r"|front-end|rendering|dark\s+mode|mobile|accessibility|a11y)\b|(?:ui|visual)\s+(?:check|review|qa|audit)\b"),
    ("code-review", r"(?:review|audit|critique)\s+(?:(?:the|this|my|our|that|these|those|a|an)\s+)*"
     r"(?:code|pr|pull|changes?|diff|branch|commit|patch|implementation|components?|functions?|modules?"
     r"|files?|api|#?\d+|\S+\.(?:py|js|ts|tsx|rs|go|java|rb))\b|(?:do|give|perform|run)\s+(?:me\s+)?"
     r"(?:a|an)\s+(?:code\s+)?review\b"),
    ("explain", r"(?:explain|describe|walk\s+me\s+through|teach\s+me|tell\s+me\s+(?:about|how|why)"
     r"|help\s+me\s+understand|how\s+(?:does|do|is|are|did)|what\s+(?:is|are|does|do)|what's"
     r"|why\s+(?:does|do|is|are|did))\s+\S"),
)]


def task(text):
    """Return one top-level task type from the opening sentence, else None."""
    text = _norm(text, TASK_MAX)
    if text is None:
        return None
    sentences = [s for s in _SENTENCE.split(text) if len(s.split()) > 2]
    opening = _unquote(sentences[0]) if sentences else None
    if not opening or _OFFENSIVE.search(opening) or _EXAMPLE.search(opening) \
            or _COND.search(opening) or _NEG.search(opening):
        return None
    found = set()
    for body, asked in _clauses(opening, False):
        for name, pattern in _TASKS:
            if pattern.match(body) and len(body.split()) >= 3 and not (
                    _FRONT_WORD.search(body) and _BACK_WORD.search(body)):
                if not asked or name == "explain" or _MODAL.match(opening):
                    found.add(name)
    return next(iter(found)) if len(found) == 1 else None


_SHELLS = {"bash", "shell", "exec_command", "local_shell", "run_shell_command"}
_SHOT = re.compile(r"^mcp__[\w-]+__(?:browser_)?(?:take_)?screenshot$")
_INTERACT = re.compile(
    r"^mcp__[\w-]*playwright[\w-]*__browser_(?:click|type|fill_form|press_key|select_option|hover|drag|handle_dialog)$")
_COMPOSE = re.compile(r"[;&|<>`$(){}\\\n\r]")
_WRAPPERS = [("rtk", "proxy"), ("rtk", "bypass"), ("rtk",), ("slot",), ("uv", "run"),
             ("poetry", "run"), ("npx",), ("bunx",), ("pnpm", "exec")]
_FAILED = re.compile(
    r"\bFAILED\b|\bFAIL\b|\bERROR\b|Traceback \(most recent call last\)|\bnot ok \d+|AssertionError"
    r"|Segmentation fault|npm ERR!")
_FAILED_ANY = re.compile(
    r"\b[1-9]\d*\s+(?:failed|errors?|failures?)\b|no\s+tests?\s+(?:ran|found)|collected\s+0\s+items"
    r"|ran\s+0\s+tests|\b0\s+passed|no\s+test\s+files\s+found", re.I)
_EXIT_KEYS = ("exit_code", "exitCode", "returncode", "return_code", "code")
_NODE_CODE_FLAGS = {"-e", "--eval", "-p", "--print", "-r", "--require", "--import", "--loader",
                    "--experimental-loader"}


def _outcome(response):
    """Return (text parts, saw exit code 0) for a clear success, else None."""
    if isinstance(response, (str, list)):
        response = {"content": response}
    if not isinstance(response, dict):
        return None
    if any(response.get(k) for k in ("is_error", "isError", "error", "interrupted", "timed_out",
                                     "timedOut", "timeout")) or response.get("success") is False:
        return None
    coded = False
    for key in _EXIT_KEYS:
        if key in response:
            if type(response[key]) is not int or response[key] != 0:
                return None
            coded = True
    if "status" in response and str(response["status"]).lower() not in (
            "ok", "success", "succeeded", "completed", "passed"):
        return None
    parts = [response[k] for k in ("stdout", "stderr", "output", "text", "message")
             if isinstance(response.get(k), str)]
    content = response.get("content")
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        if len(content) > 100:
            return None
        for item in content:
            if not isinstance(item, dict) or item.get("isError"):
                return None
            if isinstance(item.get("text"), str):
                parts.append(item["text"])
    elif content is not None:
        return None
    if sum(map(len, parts)) > OUTPUT_MAX or any(
            p.lstrip().lower().startswith(("### error", "error:")) for p in parts):
        return None
    return parts, coded


def _is_test_command(command):
    if not isinstance(command, str) or not 0 < len(command) <= COMMAND_MAX \
            or _COMPOSE.search(command) or _OFFENSIVE.search(command.lower()):
        return False
    try:
        argv = shlex.split(command)
    except ValueError:
        return False
    for _ in range(4):
        for wrapper in _WRAPPERS:
            if tuple(argv[:len(wrapper)]) == wrapper:
                argv = argv[len(wrapper):]
                break
        else:
            break
    if not argv or any("://" in a for a in argv):
        return False
    head, rest = argv[0], argv[1:]
    if head in ("pytest", "py.test", "vitest", "jest", "mocha"):
        return True
    if re.fullmatch(r"python3?(?:\.\d+)?", head):
        while rest and rest[0] in ("-B", "-I", "-u", "-s", "-S", "-E", "-O", "-b"):
            rest = rest[1:]
        return rest[:1] == ["-m"] and rest[1:2] in (["pytest"], ["unittest"])
    if head == "node":
        return "--test" in rest and not _NODE_CODE_FLAGS.intersection(rest)
    if head in ("npm", "pnpm", "yarn", "bun"):
        return rest[:1] in (["test"], ["t"]) or rest[:2] == ["run", "test"]
    return head in ("cargo", "go", "playwright") and rest[:1] == ["test"]


def tool(event):
    """Return 'screenshot', 'browser' or 'test' for a clearly successful PostToolUse event."""
    if not isinstance(event, dict) or event.get("hook_event_name", "PostToolUse") != "PostToolUse":
        return None
    name, args = event.get("tool_name"), event.get("tool_input")
    if not isinstance(name, str) or "tool_response" not in event:
        return None
    if _SHOT.match(name) or _INTERACT.match(name):
        return None if _outcome(event["tool_response"]) is None else (
            "screenshot" if _SHOT.match(name) else "browser")
    if name.lower() in _SHELLS and isinstance(args, dict) and isinstance(event["tool_response"], dict):
        if not _is_test_command(args.get("command", args.get("cmd"))):
            return None
        result = _outcome(event["tool_response"])
        if result is None:
            return None
        parts, coded = result
        output = "\n".join(parts)
        if _FAILED.search(output) or _FAILED_ANY.search(output) or not (coded or output.strip()):
            return None
        return "test"
    return None
