"""Run with python3 examples/resume-render.py and FFmpeg tools on PATH."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_clip(path):
    # ffprobe counts decoded frames, rather than reading the container's frame count.
    probe = subprocess.run([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
        "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", path,
    ], capture_output=True, text=True)
    require(probe.returncode == 0 and not probe.stderr,
            f"Could not decode {path.name} with ffprobe. {probe.stderr.strip()}")
    require(probe.stdout.strip() == "10", f"Expected 10 decoded frames in {path.name}.")


def render(path, pattern):
    result = subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi",
        "-i", f"{pattern}=size=160x90:rate=10", "-t", "1", "-c:v", "mpeg4", path,
    ], capture_output=True, text=True)
    require(result.returncode == 0,
            f"Could not render {path.name} with ffmpeg. {result.stderr.strip()}")
    verify_clip(path)


def progress_note(digest):
    return f"Verify one.mp4 SHA256 {digest}. Next render two.mp4."


def worker():
    prompt = sys.stdin.read()
    first = Path("one.mp4")
    _, marker, checkpoint = prompt.partition("[checkpoint] ")
    if not marker:
        note_file = os.environ.get("AOPS_CHECKPOINT_FILE")
        require(note_file, "The first worker did not receive a checkpoint note file.")
        render(first, "testsrc2")
        Path(note_file).write_text(progress_note(sha256(first)), encoding="utf-8")
        # Leave the finished clip and note for aops to recover after the timeout.
        time.sleep(12)
        raise RuntimeError("aops did not stop the first worker after four seconds.")

    # aops adds the saved progress as JSON on the line after the checkpoint header.
    _, _, progress = checkpoint.partition("\n")
    saved = json.loads(progress.partition("\n")[0])
    require(saved.get("note") == progress_note(sha256(first)),
            "one.mp4 does not match the SHA256 in the saved worker note.")
    verify_clip(first)
    render(Path("two.mp4"), "smptebars")
    print("Verified one.mp4 and rendered two.mp4.")


def demo(home, work):
    script = Path(__file__).resolve()
    cli = script.parents[1] / "bin" / "aops"
    require(cli.is_file(), f"Could not find aops at {cli}.")
    for tool in ("ffmpeg", "ffprobe"):
        require(shutil.which(tool), f"Could not find {tool} on PATH.")
        # Do first-launch checks outside the four-second render budget.
        subprocess.run([tool, "-version"], check=True, stdout=subprocess.DEVNULL, timeout=30)

    home.mkdir(mode=0o700)
    work.mkdir(mode=0o700)
    shutil.copyfile(script, work / "worker.py")
    # Start with an allowlist so the demo cannot inherit a real aops run or registry.
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "AOPS_HOME": str(home),
        "AOPS_NO_DISCOVER": "1",
    }
    (home / "operators.yaml").write_text(f"""\
auto_discover: false
operators:
  render:
    enabled: true
    cli: {json.dumps(sys.executable)}
    invoke:
      argv: [worker.py, --worker]
      stdin: prompt
      access:
        write: []
    models:
      - id: local
    accounts:
      - name: demo
""", encoding="utf-8")
    (home / "routing.yaml").write_text("""\
task_types:
  video-recording:
    access: write
    auto_checkpoint: true
    route:
      - operator: render
        model: local
""", encoding="utf-8")

    def aops(*args, expected=0):
        result = subprocess.run([sys.executable, cli, *args], env=env, cwd=work,
                                capture_output=True, text=True, timeout=35)
        if result.returncode != expected:
            detail = result.stderr.strip() or result.stdout.strip()
            raise RuntimeError(f"aops {' '.join(args[:2])} exited with {result.returncode}. {detail}")
        return result.stdout

    task = ("run", "--task-type", "video-recording", "--prompt", "Render two test clips.",
            "--json", "--quiet", "--no-fallback", "--max-wait", "0")
    print("Rendering one.mp4, then waiting for a deliberate timeout.", flush=True)
    stopped = json.loads(aops(*task, "--timeout", "4", expected=4))
    require(stopped.get("outcome") == "timeout" and stopped.get("resume_available") is True,
            f"Expected a resumable timeout. aops reported {stopped.get('outcome')}.")
    key = stopped.get("checkpoint_key")
    require(key, "aops did not return a generated checkpoint key.")
    record = json.loads(aops("checkpoint", "show", key))
    require(record.get("automatic") is True and record.get("status") == "timeout",
            "Expected an automatic checkpoint for the timed-out attempt.")
    first = work / "one.mp4"
    require(first.is_file() and record.get("note"),
            "The worker stopped before it saved the note. Check ffmpeg and ffprobe, "
            "then retry when the machine can render a tiny clip in four seconds.")
    before = sha256(first), first.stat().st_mtime_ns
    require(record.get("note") == progress_note(before[0]) and record.get("note_updated_at"),
            "The automatic checkpoint is missing the first worker's SHA256 note.")
    require("files" not in record, "Expected an automatic checkpoint with no file list.")
    print("The worker timed out after 4 seconds. aops saved its note.", flush=True)
    print(f"Before resume  {before[0]}  mtime_ns={before[1]}")

    resumed = json.loads(aops(*task, "--task-key", key, "--resume", "--timeout", "15"))
    require(resumed.get("ok") is True and resumed.get("resume_available") is False,
            "The resumed attempt did not finish successfully.")
    after = sha256(first), first.stat().st_mtime_ns
    print(f"After resume   {after[0]}  mtime_ns={after[1]}")
    require(before == after,
            "one.mp4 changed during the resumed attempt.")
    verify_clip(first)
    verify_clip(work / "two.mp4")
    require(not aops("checkpoint", "list").strip(), "The automatic checkpoint was not cleared.")
    print("The SHA256 and modification time of one.mp4 stayed the same.")
    print("Each clip decoded to 10 frames. aops cleared the automatic checkpoint.")


if __name__ == "__main__":
    is_worker = sys.argv[1:] == ["--worker"]
    try:
        if is_worker:
            worker()
        else:
            with tempfile.TemporaryDirectory(prefix="aops-resume-render-") as tmp:
                root = Path(tmp)
                demo(root / "home", root / "work")
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        # aops reports a failed worker's stdout as its attempt reason.
        print(f"resume-render: {error}", file=sys.stdout if is_worker else sys.stderr)
        sys.exit(1)
