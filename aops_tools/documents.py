"""Local extraction only. Run in the locked tool virtualenv."""

from pathlib import Path
from urllib.parse import unquote, urlsplit
import json
import re
import sys
import zipfile


def extract(path):
    from scrapling import Selector

    doc = Selector(content=path.read_bytes())
    result = dict(
        file=str(path),
        title=" ".join(doc.css("title::text").getall()).strip()[:250],
        emails=[],
        phones=[],
        whatsapp=[],
        instagram=[],
        facebook=[],
        contact_links=[],
    )
    for raw in doc.css("a::attr(href)").getall():
        url = raw.strip()
        try:
            link = urlsplit(url)
            host = (link.hostname or "").lower()
        except ValueError:
            continue
        if link.scheme == "mailto":
            for part in unquote(link.path).split(","):
                if re.fullmatch(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+", part.strip()):
                    result["emails"].append(part.strip())
        elif link.scheme == "tel" and re.fullmatch(r"[+0-9 ().-]{5,40}", unquote(link.path)):
            result["phones"].append(unquote(link.path))
        elif link.scheme in ("", "http", "https") and not link.username and not link.password:
            for domain, key in [
                ("wa.me", "whatsapp"),
                ("whatsapp.com", "whatsapp"),
                ("instagram.com", "instagram"),
                ("facebook.com", "facebook"),
            ]:
                if host == domain or host.endswith("." + domain):
                    if host == "api.whatsapp.com" and link.path.rstrip("/") == "/send":
                        from urllib.parse import parse_qs

                        number = parse_qs(link.query).get("phone", [""])[0].strip()
                        if re.fullmatch(r"\+?\d{6,16}", number):
                            result[key].append("https://wa.me/" + number.lstrip("+"))
                    else:
                        result[key].append("https://" + host + link.path)
                    break
            else:
                if re.search(r"contact|enquir|inquir|reach-us", link.path, re.I):
                    result["contact_links"].append(url.split("?", 1)[0].split("#", 1)[0])
    text = doc.get_all_text(
        separator=" ", strip=True, ignore_tags=("script", "style", "noscript", "template")
    )
    result["emails"] += re.findall(r"(?<![\w.+-])[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[A-Za-z]{2,24}\b", text)
    return {k: list(dict.fromkeys(v))[:30] if isinstance(v, list) else v for k, v in result.items()}


def convert(path):
    from markitdown import MarkItDown, StreamInfo

    ext = path.suffix.lower()
    if ext in (".xlsx", ".docx", ".pptx"):
        with zipfile.ZipFile(path) as package:
            if sum(i.file_size for i in package.infolist()) > 128 * 1024 * 1024:
                raise ValueError("Office document exceeds the 128 MiB unpacked limit")
    with path.open("rb") as stream:
        doc = MarkItDown(enable_plugins=False).convert_stream(stream, stream_info=StreamInfo(extension=ext))
    return doc.text_content


if __name__ == "__main__":
    try:
        if sys.argv[1] == "read":
            print(convert(Path(sys.argv[2])))
        else:
            print(
                json.dumps(
                    {
                        "status": "unverified public contact candidates",
                        "pages": [extract(Path(p)) for p in sys.argv[2:]],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
    except Exception as err:
        sys.exit(f"Local extraction failed ({type(err).__name__}). Check the file format and size.")
