"""Isolated, unauthenticated responsive and accessibility checks."""

import json
import ipaddress
import os
import re
import socket
from pathlib import Path
import sys
from urllib.parse import urlsplit, urljoin, unquote
from playwright.sync_api import sync_playwright, Error as BrowserError

AUTO = os.environ.get("AOPS_AUTOMATIC_TOOL") == "1"
AXE = (
    Path(os.environ.get("AOPS_HOME", Path.home() / ".agent-ops"))
    / "toolkit/npm/node_modules/axe-core/axe.min.js"
)
# Run this in a clean context per width. No clicks or submitted forms.
CHECK = """width => {
  const visible = e => e.getClientRects().length > 0;
  const missing = new Set();
  for (const a of document.querySelectorAll('a[href^="#"]')) {
    const hash = a.getAttribute("href").slice(1);
    if (!hash || hash.startsWith('/') || hash.startsWith('!')) continue;
    let key = hash;
    try { key=decodeURIComponent(hash); } catch {}
    if (!document.getElementById(key) && !document.getElementsByName(key).length &&
        key.toLowerCase()!=="top") missing.add(hash.slice(0,100));
  }
  const photos = Array.from(document.images).filter(visible);
  return {
    overflow_px: Math.max(0, document.documentElement.scrollWidth - width),
    missing_anchors: Array.from(missing).slice(0,25),
    images: photos.length,
    failed_images: photos.filter(e=>e.complete && !e.naturalWidth).length,
    unloaded_images: photos.filter(e=>!e.complete).length,
    h1_count: document.querySelectorAll('h1').length
  };
}"""
SCAN = """async () => {
 const options = {runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']}};
 const report=await Promise.race([axe.run(document,options),
    new Promise((_,reject)=>setTimeout(()=>reject(Error('axe timeout')),25000))]);
 return {manual_checks:report.incomplete.length,
         violations:report.violations.map(v=>({rule:v.id,impact:v.impact,
           issue:v.help, count:v.nodes.length, selectors:v.nodes.slice(0,3).map(n=>n.target.join(' ').slice(0,140))}))};
}"""


def _origin(url):
    p = urlsplit(url)
    return (p.scheme, p.hostname, p.port or (443 if p.scheme == "https" else 80))


class _LoopbackPool:
    """Choose a working localhost address once, before any request has been sent."""

    def __init__(self, pools):
        self.pools = pools

    def urlopen(self, *args, **kwargs):
        from urllib3.exceptions import ConnectTimeoutError

        while True:
            try:
                response = self.pools[0].urlopen(*args, **kwargs)
            except ConnectTimeoutError:  # Includes NewConnectionError, never a read or TLS failure.
                if len(self.pools) == 1:
                    raise
                self.pools.pop(0).close()
                continue
            for other in self.pools[1:]:
                other.close()
            self.pools = self.pools[:1]
            return response

    def close(self):
        for pool in self.pools:
            pool.close()


def _pinned_pool(url):
    """Resolve once. Use only a validated numeric address, with the original HTTPS identity."""
    import urllib3

    scheme, host, port = _origin(url)
    local = host in ("localhost", "127.0.0.1", "::1")
    addresses = [
        ipaddress.ip_address(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ]
    if local:
        addresses = [ip for ip in addresses if ip.is_loopback]
    elif scheme != "https" or any(not ip.is_global or ip.is_multicast for ip in addresses):
        raise ValueError("Public HTTPS or an explicit loopback server is required.")
    if not addresses:
        raise ValueError("No eligible address.")

    def pool(ip):
        if scheme == "https":
            return urllib3.HTTPSConnectionPool(
                str(ip), port=port, assert_hostname=host, server_hostname=host, cert_reqs="CERT_REQUIRED"
            )
        return urllib3.HTTPConnectionPool(str(ip), port=port)

    candidates = sorted(dict.fromkeys(addresses), key=lambda ip: ip.version)
    if host == "localhost" and len(candidates) > 1:
        return _LoopbackPool([pool(ip) for ip in candidates])
    return pool(candidates[0])


def _serve(route, origin, pool, navigation):
    """Browser traffic for automatic URL checks uses the pinned connection only."""
    import urllib3

    req = route.request
    current = req.url
    try:
        for _ in range(6):
            target = urlsplit(current)
            if (
                _origin(current) != origin
                or target.username is not None
                or target.password is not None
                or re.search(
                    r"(?i)(?:/|^)(?:api|auth|logout|signout|sign-out|reset|remove|delete|unsubscribe|callback|token)(?:/|$)",
                    unquote(target.path),
                )
            ):
                break
            path = (target.path or "/") + ("?" + target.query if target.query else "")
            headers = {"Host": target.netloc, "Accept-Encoding": "identity"}
            for key in ("user-agent", "accept", "accept-language", "range"):
                if key in req.headers:
                    headers[key] = req.headers[key]
            response = pool.urlopen(
                req.method,
                path,
                headers=headers,
                redirect=False,
                retries=False,
                preload_content=False,
                timeout=12,
            )
            try:
                if response.status in (301, 302, 303, 307, 308):
                    updated = urljoin(current, response.headers.get("location", ""))
                    if _origin(updated) != origin or updated == current:
                        break
                    if req.is_navigation_request() and req.frame.parent_frame is None:
                        # Let page.goto establish the redirected base URL for relative links and scripts.
                        navigation.append(updated)
                        route.fulfill(status=200, content_type="text/html", body="")
                        return True
                    current = updated
                    continue
                data = response.read(32 * 1024 * 1024 + 1, decode_content=True)
                if len(data) > 32 * 1024 * 1024:
                    break
                safe = {
                    k: v
                    for k, v in response.headers.items()
                    if k.lower()
                    not in {
                        "content-encoding",
                        "transfer-encoding",
                        "content-length",
                        "connection",
                        "location",
                        "set-cookie",
                        "refresh",
                        "alt-svc",
                        "link",
                    }
                }
                route.fulfill(status=response.status, headers=safe, body=data)
                return True
            finally:
                response.close()
                response.release_conn()
    except (OSError, ValueError, BrowserError, urllib3.exceptions.HTTPError):
        pass
    return False


def check(browser, url, width, shots, allow_external, pool=None):
    blocked = set()
    navigation = []
    errors = []
    origin = _origin(url)

    def handle(route):
        req = route.request
        target = urlsplit(req.url)
        safe = req.method in ("GET", "HEAD", "OPTIONS")
        local = target.scheme in ("file", "data", "blob", "about")
        allowed = (
            local or _origin(req.url) == origin or (allow_external and target.scheme in ("http", "https"))
        )
        if safe and allowed and AUTO and target.scheme in ("http", "https"):
            if pool is None or not _serve(route, origin, pool, navigation):
                blocked.add(req.url)
                route.abort()
        elif safe and allowed:
            route.continue_()
        else:
            blocked.add(req.url)
            route.abort()

    ctx = browser.new_context(
        viewport={"width": width, "height": 844 if width < 850 else 940},
        reduced_motion="reduce",
        service_workers="block",
        accept_downloads=False,
        has_touch=width <= 768,
        is_mobile=width <= 768,
    )
    try:
        ctx.route("**/*", handle)
        ctx.route_web_socket("**/*", lambda ws: ws.close())
        page = ctx.new_page()
        page.set_default_timeout(16000)
        page.on("pageerror", lambda e: errors.append(type(e).__name__))
        current = url
        for _ in range(6):
            response = page.goto(current, wait_until="load", timeout=24000)
            if not navigation:
                break
            current = navigation.pop()
        else:
            raise ValueError("Too many redirects")
        if response and response.status >= 400:
            raise ValueError(f"HTTP {response.status}")
        page.evaluate("() => Promise.race([document.fonts.ready, new Promise(r=>setTimeout(r,3000))])")
        page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
        result = page.evaluate(CHECK, width)
        result.update(width=width, viewport=page.evaluate("innerWidth"))
        if shots:
            name = shots / f"{width}.png"
            png = page.screenshot(animations="disabled", timeout=12000)
            with name.open("xb") as f:
                f.write(png)
            result["screenshot"] = str(name)
        page.add_script_tag(path=str(AXE))
        result.update(page.evaluate(SCAN))
        result.update(blocked_requests=len(blocked), page_errors=len(errors))
        result["issues"] = bool(
            result["overflow_px"]
            or width != result["viewport"]
            or result["violations"]
            or result["missing_anchors"]
            or result["failed_images"]
            or errors
        )
        return result
    finally:
        ctx.close()


def main():
    url, widths, directory, external = sys.argv[1:]
    pool = _pinned_pool(url) if AUTO and urlsplit(url).scheme in ("http", "https") else None
    shots = Path(directory) if directory else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True, mode=0o700)
        if any((shots / (w + ".png")).exists() for w in widths.split(",")):
            sys.exit("Screenshot already exists. Choose a new output directory.")
    rows = []
    with sync_playwright() as pw:
        args = ["--host-resolver-rules=MAP * ~NOTFOUND", "--disable-background-networking"] if AUTO else []
        chrome = os.environ.get("HYPERFRAMES_BROWSER_PATH") or None
        b = pw.chromium.launch(executable_path=chrome, args=args)
        try:
            for width in map(int, widths.split(",")):
                try:
                    rows.append(check(b, url, width, shots, external == "yes", pool))
                except (ValueError, BrowserError) as e:
                    rows.append({"width": width, "error": str(e).splitlines()[0].split(" at http")[0][:140]})
        finally:
            b.close()
            if pool:
                pool.close()
    print(json.dumps({"engine": "Playwright + axe-core", "checks": rows}, indent=2))
    if any("error" in r for r in rows):
        return 2
    return 1 if any(r["issues"] for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
