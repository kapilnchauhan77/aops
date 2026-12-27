"""Publish only a reviewed, built-in generic skill, never learned project data."""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess


def preview(rule, repo, actions):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9][\w.-]{0,99}", repo, re.ASCII):
        raise ValueError("Use a GitHub OWNER/REPO.")
    if rule["state"] not in {"manual", "auto"} or rule["action"] not in actions or rule["action"] in {"check", "instruction"}:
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


def deliver(gh, dest, readback, cwd):
    encoded = base64.b64encode(dest["content"].encode()).decode()
    command = [gh, "api", "--hostname", "github.com", "--method", "GET" if readback else "PUT",
               f"repos/{dest['repo']}/contents/{dest['path']}"]
    payload = ""
    if not readback:
        command += ["--input", "-"]
        # No SHA: the GitHub Contents API cannot overwrite an existing file.
        payload = json.dumps({"message": "Add a reusable AOPS follow-up skill", "content": encoded})
    try:
        proc = subprocess.run(command, input=payload, text=True, capture_output=True, timeout=18, cwd=cwd,
                              env={**os.environ, "GH_PROMPT_DISABLED": "1"})
        if proc.returncode:
            return False
        data = json.loads(proc.stdout)
        if readback:
            return data.get("path") == dest["path"] and "".join(data["content"].split()) == encoded
        entry = data["content"]
        return entry["path"] == dest["path"] and bool(data["commit"]["sha"])
    except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError, AttributeError):
        return False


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
    confirmed = deliver(gh, dest, args.reconcile, project.store)
    with project.edit() as state:
        recorded = state["rules"].get(args.id, {}).get("sharing", {})
        if recorded.get("digest") != dest["digest"]:
            raise ValueError("Approval changed. Inspect GitHub before any further action.")
        if recorded["status"] != "published":
            recorded["status"] = "published" if confirmed else "unknown"
    if recorded["status"] != "published":
        raise ValueError("Could not confirm publication. Inspect the destination and use --reconcile. No retry sent.")
    return recorded
