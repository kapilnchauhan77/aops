"""Publish only a reviewed, built-in generic skill, never learned project data."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import subprocess

TRIGGERS = runpy.run_path(str(Path(__file__).with_name("learn.py")))["TRIGGERS"]


def preview(rule, repo, actions):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9][\w.-]{0,99}", repo, re.ASCII):
        raise ValueError("Use a GitHub OWNER/REPO.")
    if (rule["state"] not in {"manual", "auto"} or rule["after"] not in TRIGGERS
            or rule["action"] not in actions or rule["action"] in {"check", "instruction"}):
        raise ValueError("Only approved, portable templates can be shared.")
    name = "aops-" + rule["action"]
    action = actions[rule["action"]]
    trigger = rule["after"]
    text = (f"---\nname: {name}\ndescription: Use after {trigger} when the user wants this follow-up. "
            f"{action}\n---\n\n# {name}\n\n{action}\n\n"
            "Stay within the current task and its permissions. Use project-approved checks. "
            "Report the observed result and any remaining uncertainty.\n")
    path = f"skills/{name}/SKILL.md"
    token = hashlib.sha256(json.dumps([rule["id"], repo, path, text]).encode()).hexdigest()
    return {"repo": repo, "path": path, "content": text, "digest": token}


def response(stdout):
    """Parse gh api --include output. Missing or malformed headers prove nothing."""
    headers, separator, body = stdout.replace("\r\n", "\n").partition("\n\n")
    lines = headers.splitlines()
    status = re.fullmatch(r"HTTP/\d+(?:\.\d+)? (\d{3})(?: .*)?", lines[0] if lines else "")
    if not separator or not status:
        return None, {}, None
    fields = {}
    for line in lines[1:]:
        key, colon, value = line.partition(":")
        if not colon:
            return None, {}, None
        fields[key.lower()] = value.strip()
    return int(status[1]), fields, json.loads(body)


def deliver(gh, dest, readback, cwd):
    env = {**os.environ, "GH_PROMPT_DISABLED": "1"}
    if not readback:
        # No write can have happened if this preflight fails.
        try:
            auth = subprocess.run([gh, "auth", "status", "--active", "--hostname", "github.com"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=18, cwd=cwd, env=env)
            if auth.returncode:
                return "rejected"
        except (OSError, subprocess.TimeoutExpired):
            return "rejected"
    encoded = base64.b64encode(dest["content"].encode()).decode()
    command = [gh, "api", "--include", "--hostname", "github.com", "--method", "GET" if readback else "PUT",
               f"repos/{dest['repo']}/contents/{dest['path']}"]
    payload = ""
    if not readback:
        command += ["--input", "-"]
        # No SHA: the GitHub Contents API cannot overwrite an existing file.
        payload = json.dumps({"message": "Add a reusable AOPS follow-up skill", "content": encoded})
    try:
        proc = subprocess.run(command, input=payload, text=True, capture_output=True, timeout=18, cwd=cwd,
                              env=env)
        status, headers, data = response(proc.stdout)
        if proc.returncode:
            if not readback and isinstance(data, dict):
                message = data.get("message")
                if status == 401 or (
                    status == 403 and "retry-after" not in headers
                    and headers.get("x-ratelimit-remaining") != "0"
                    and message in {"Resource not accessible by integration",
                                    "Resource not accessible by personal access token",
                                    "Must have push access to repository",
                                    "Requires authentication"}
                ):
                    return "rejected"
            return "unknown"
        if status not in {200, 201} or not isinstance(data, dict):
            return "unknown"
        if readback:
            matches = data.get("path") == dest["path"] and "".join(data["content"].split()) == encoded
            return "published" if matches else "unknown"
        entry = data["content"]
        sha = data["commit"]["sha"]
        return "published" if entry["path"] == dest["path"] and isinstance(sha, str) and sha else "unknown"
    except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError, AttributeError):
        return "unknown"


def share(project, args, actions):
    if args.reconcile and args.confirm:
        raise ValueError("Choose confirmation or readback.")
    with project.edit() as state:
        rule = state["rules"].get(args.id)
        if not rule:
            raise ValueError("Unknown rule.")
        dest = preview(rule, args.repo, actions)
        previous = rule.get("sharing", {})
        status = previous.get("status")
        same = previous.get("digest") == dest["digest"]
        if status == "published":
            if not same:
                raise ValueError("Already shared. No second destination was authorized.")
            return previous
        if args.reconcile:
            if status not in {"pending", "unknown"} or not same:
                raise ValueError("No matching uncertain publication.")
        elif status in {"pending", "unknown"}:
            raise ValueError("Publication may have succeeded. Use --reconcile before any further action.")
        elif not args.confirm:
            rule["sharing"] = {"status": "preview", "digest": dest["digest"]}
            return dest
        elif status != "preview" or not same or args.confirm != dest["digest"]:
            raise ValueError("Preview the exact skill and destination. Confirm only with the user's separate yes.")
        gh = shutil.which("gh")
        if not gh or not os.path.isabs(gh):
            raise ValueError("Install and sign in to the GitHub CLI before sharing.")
        if not args.reconcile:
            rule["sharing"]["status"] = "pending"
            rule["sharing"]["attempt"] = secrets.token_hex(16)
        attempt = rule["sharing"].get("attempt")
    outcome = deliver(gh, dest, args.reconcile, project.store)
    with project.edit() as state:
        recorded = state["rules"].get(args.id, {}).get("sharing", {})
        if recorded.get("digest") != dest["digest"] or recorded.get("attempt") != attempt:
            raise ValueError("Approval changed. Inspect GitHub before any further action.")
        if args.reconcile and recorded.get("status") not in {"pending", "unknown", "published"}:
            raise ValueError("Publication state changed. Preview again before confirming.")
        if recorded["status"] != "published":
            if outcome == "rejected" and not args.reconcile:
                recorded.pop("attempt", None)
                recorded["status"] = "rejected"
            else:
                recorded["status"] = outcome
    if recorded["status"] == "rejected":
        raise ValueError("GitHub authentication or authorization failed. Fix access, preview again and confirm separately.")
    if recorded["status"] != "published":
        raise ValueError("Could not confirm publication. Inspect the destination and use --reconcile. No retry sent.")
    return recorded
