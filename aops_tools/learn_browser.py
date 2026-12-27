"""Run the bundled browser check on an approved local target in a fresh context."""
import os
from pathlib import Path
import re
import runpy
import sys
import tempfile
from urllib.parse import urlsplit


def target(root, page):
    if re.fullmatch(r"http://(?:localhost|127\.0\.0\.1):[0-9]{1,5}(?:/[\w./-]*)?", page):
        url = urlsplit(page)
        if url.port and url.port >= 1024 and ".." not in url.path.split("/"):
            return page
    file = root / page
    if (not Path(page).is_absolute() and file.suffix.lower() in {".html", ".htm"}
            and ".." not in file.parts and file.resolve() == file and file.is_file()):
        return file.as_uri()
    raise ValueError("Use a local HTML file or a loopback development URL without credentials or query strings.")


def run(page, directory):
    url = target(Path.cwd(), page)
    os.environ["AOPS_AUTOMATIC_TOOL"] = "1"
    browser = runpy.run_path(str(Path(__file__).with_name("browser.py")))
    if not directory:
        sys.argv = ["browser", url, "390,1280", "", "no"]
        return browser["main"]()
    output = Path(directory)
    if output.resolve() != output:
        raise ValueError("Refusing redirected screenshot output.")
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        sys.argv = ["browser", url, "390,1280", temp, "no"]
        code = browser["main"]()
        for png in Path(temp).glob("*.png"):
            png.chmod(0o600)
            png.replace(output / png.name)
        return code


if __name__ == "__main__":
    sys.exit(run(*sys.argv[1:]))
