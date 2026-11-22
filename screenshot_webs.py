"""Take period-appropriate 800x600 screenshots of the websites in web_metadata.yaml.

Each site's canon_url (a Wayback Machine capture) is rendered without the
Wayback toolbar or link rewriting: the browser navigates to the *original* URL
and every request is transparently routed to the `id_` (raw original bytes)
copy in the Wayback Machine, at the timestamp of the canon_url. This way
relative, root-relative and absolute links all resolve into the archive, and
nothing is ever fetched from the live web. Flash content is rendered with the
Ruffle emulator.

Output: web_images/{id}.png

If an automatic screenshot is unsatisfactory (broken Flash, etc.), place a
hand-made replacement in web_images/{id}_manual.png; it takes precedence
(see `web_image_path`) and the site is skipped here.

Archive responses are cached in .wayback_cache/ so re-runs don't hammer the
Wayback Machine (which temporarily bans IPs that send too many requests).
Delete the directory to start fresh.

Usage:
    python screenshot_webs.py            # screenshot sites lacking an image
    python screenshot_webs.py 2 14 31    # only these ids (re-taking them)
    python screenshot_webs.py --force    # re-take everything
    python screenshot_webs.py --headed   # watch the browser work
"""

import argparse
import asyncio
import hashlib
import io
import json
import re
import sys
import tarfile
import time
import urllib.request
from urllib.parse import urljoin
from pathlib import Path

import yaml
from playwright.async_api import Route, async_playwright

WEB_METADATA = Path("./web_metadata.yaml")
OUTPUT_DIR = Path("./web_images")
CACHE_DIR = Path("./.wayback_cache")

VIEWPORT = {"width": 800, "height": 600}

RUFFLE_VERSION = "0.8.0"
RUFFLE_DIR = Path(f"./.ruffle/{RUFFLE_VERSION}")
# Fake origin from which the pages load Ruffle; served from RUFFLE_DIR.
RUFFLE_ORIGIN = "https://ruffle.invalid/"
RUFFLE_TAG = (
    b"<script>window.RufflePlayer=window.RufflePlayer||{};"
    b"window.RufflePlayer.config={publicPath:'" + RUFFLE_ORIGIN.encode() + b"',"
    b"autoplay:'on',unmuteOverlay:'hidden',splashScreen:false,"
    b"contextMenu:'off',warnOnUnsupportedContent:false,letterbox:'on',"
    b"logLevel:'error'};</script>"
    b"<script src='" + RUFFLE_ORIGIN.encode() + b"ruffle.js'></script>"
)
# Run in every frame before capturing: hide Ruffle's UI that a 2000s visitor
# wouldn't have seen. A SWF missing from the archive becomes an empty box
# (like a broken plugin in IE) instead of Ruffle's big error screen.
RUFFLE_CLEANUP_JS = """() => {
    let flash = 0;
    for (const p of document.querySelectorAll('ruffle-player, ruffle-object, ruffle-embed')) {
        flash++;
        const root = p.shadowRoot;
        if (!root) continue;
        root.querySelectorAll('.modal').forEach(m => m.classList.add('hidden'));
        const panic = root.querySelector('#panic');
        if (panic) panic.style.visibility = 'hidden';
    }
    return flash;
}"""

# Wayback adds a CSP restricting everything to archive.org, which would block
# our original-domain requests and Ruffle; drop it and friends.
STRIPPED_HEADERS = {
    "content-security-policy",
    "content-security-policy-report-only",
    "permissions-policy",
    "x-frame-options",
    "content-length",
    "content-encoding",  # body is already decoded by route.fetch
    "transfer-encoding",
    "link",
    "set-cookie",
}

WAYBACK_RE = re.compile(r"^(?:https?://)?web\.archive\.org/web/(\d{1,14})[a-z_]*/(.+)$")

NAVIGATION_TIMEOUT_MS = 600_000  # long, so that a page can wait out a rate-limit pause
NETWORK_IDLE_TIMEOUT_MS = 30_000
FETCH_TIMEOUT_MS = 60_000
FLASH_SETTLE_MS = 6_000  # let SWF intros/animations play a bit
STATIC_SETTLE_MS = 1_500  # let GIFs / marquees / JS settle

# Be nice to the Wayback Machine. Exceeding its rate limit gets the IP
# refused (ECONNREFUSED) for a few minutes; when that happens, all fetches
# pause together.
MAX_CONCURRENT_FETCHES = 2
MIN_FETCH_INTERVAL_S = 2.0  # per HTTP request, redirects included
MAX_RETRIES = 5
MAX_REDIRECTS = 10
RETRY_BASE_DELAY_S = 60  # doubles each retry: 60, 120, 240, ...
URL_ERROR_RETRIES = 2  # for errors specific to one URL (e.g. truncated record)
URL_ERROR_DELAY_S = 5
# Identifies us to the Wayback Machine (pages still see a normal browser UA).
USER_AGENT = "Czechoslovak Game Archive Bot (herniarchiv.cz, info@herniarchiv.cz)"


def web_image_path(web_id) -> Path | None:
    """Best available screenshot for a website: the manual one wins."""
    for name in (f"{web_id}_manual.png", f"{web_id}.png"):
        path = OUTPUT_DIR / name
        if path.is_file():
            return path
    return None


def load_sites() -> list[dict]:
    """Return [{key, id, timestamp, url}] from web_metadata.yaml.

    Each site in the YAML is a list of single-key dicts; flatten it.
    """
    with WEB_METADATA.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    sites = []
    for key, entries in data.items():
        fields = {}
        for entry in entries:
            fields.update(entry)
        canon_url = fields.get("canon_url")
        match = WAYBACK_RE.match(canon_url or "")
        if not match:
            print(f"!! {key}: canon_url is not a Wayback URL, skipping: {canon_url!r}")
            continue
        timestamp, url = match.groups()
        if not re.match(r"^https?://", url):
            url = "http://" + url
        sites.append({"key": key, "id": fields["id"], "timestamp": timestamp, "url": url})
    return sites


def ensure_ruffle() -> None:
    """Download the self-hosted Ruffle package from npm once."""
    if (RUFFLE_DIR / "ruffle.js").is_file():
        return
    tarball = f"https://registry.npmjs.org/@ruffle-rs/ruffle/-/ruffle-{RUFFLE_VERSION}.tgz"
    print(f"Downloading Ruffle {RUFFLE_VERSION}...")
    with urllib.request.urlopen(tarball) as response:
        data = response.read()
    RUFFLE_DIR.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            name = Path(member.name)
            # Flat package: package/ruffle.js, package/*.wasm, ...
            if not member.isfile() or len(name.parts) != 2:
                continue
            (RUFFLE_DIR / name.name).write_bytes(tar.extractfile(member).read())


def normalize_url(url: str) -> str:
    """Compare URLs the way Wayback does: ignore scheme, default ports and host case."""
    host, _, rest = re.sub(r"^https?://", "", url).partition("/")
    host = host.lower().removesuffix(":80").removesuffix(":443")
    return f"{host}/{rest}"


def inject_ruffle(html: bytes) -> bytes:
    """Insert the Ruffle loader as early as possible without breaking the doctype.

    Works on raw bytes so the page's original encoding (often windows-1250
    or iso-8859-2) is left intact.
    """
    for pattern in (rb"<head\b[^>]*>", rb"<html\b[^>]*>"):
        match = re.search(pattern, html, re.IGNORECASE)
        if match:
            return html[: match.end()] + RUFFLE_TAG + html[match.end() :]
    if re.match(rb"\s*<!doctype", html, re.IGNORECASE):
        end = html.index(b">") + 1
        return html[:end] + RUFFLE_TAG + html[end:]
    return RUFFLE_TAG + html


class WaybackRouter:
    """Serves every browser request from the Wayback Machine (id_ mode), politely and cached."""

    def __init__(self):
        self.semaphore = asyncio.Semaphore(MAX_CONCURRENT_FETCHES)
        self.next_fetch = 0.0  # monotonic time before which no fetch may start
        self.interval_lock = asyncio.Lock()
        self.fetched = 0
        self.failed = 0

    def handler(self, timestamp: str):
        async def handle(route: Route) -> None:
            try:
                await self.handle(route, timestamp)
            except Exception as e:
                if "closed" not in str(e):  # page closed while loading; ignore
                    print(f"   !! router error for {route.request.url}: {e}")
                    try:
                        await route.abort()
                    except Exception:
                        pass

        return handle

    async def handle(self, route: Route, timestamp: str) -> None:
        request = route.request
        url = request.url

        if url.startswith(RUFFLE_ORIGIN):
            path = RUFFLE_DIR / url.removeprefix(RUFFLE_ORIGIN).split("?")[0]
            if path.is_file():
                content_type = "application/wasm" if path.suffix == ".wasm" else "text/javascript"
                await route.fulfill(body=path.read_bytes(), content_type=content_type)
            else:
                await route.fulfill(status=404)
            return

        if not url.startswith(("http://", "https://")):
            await route.continue_()
            return

        match = WAYBACK_RE.match(url)
        if match:
            # Already an archive URL (e.g. hard-coded in the page); force id_ mode.
            archive_url = f"https://web.archive.org/web/{match[1]}id_/{match[2]}"
        else:
            archive_url = f"https://web.archive.org/web/{timestamp}id_/{url}"

        cached = await self.fetch(route, archive_url)
        if cached is None:
            self.failed += 1
            await route.abort()
            return
        status, headers, body = cached

        if status >= 400:
            # Don't render Wayback's own "not archived" pages inside frames.
            await route.fulfill(status=status, body=b"")
            return
        if 300 <= status < 400:
            await route.fulfill(status=status, headers={"location": headers["location"]}, body=b"")
            return
        if request.resource_type == "document" and "html" in headers.get("content-type", "html"):
            body = inject_ruffle(body)
        await route.fulfill(status=status, headers=headers, body=body)

    async def fetch(self, route: Route, archive_url: str):
        """Fetch (or load from cache) an archived resource: (status, headers, body).

        Wayback redirects to the nearest capture of the same URL are followed
        here. Redirects that the original site itself made are returned as
        redirects to the *original* target URL, so the browser re-requests it
        (through this router) and resolves relative links against it.
        """
        key = hashlib.sha256(archive_url.encode()).hexdigest()
        meta_path = CACHE_DIR / f"{key}.json"
        body_path = CACHE_DIR / f"{key}.body"
        if meta_path.is_file() and body_path.is_file():
            meta = json.loads(meta_path.read_text())
            return meta["status"], meta["headers"], body_path.read_bytes()

        url = archive_url
        for _hop in range(MAX_REDIRECTS):
            response = await self.fetch_once(route, url)
            if response is None:
                return None
            status = response.status
            headers = {k: v for k, v in response.headers.items() if k.lower() not in STRIPPED_HEADERS}
            location = response.headers.get("location")
            if 300 <= status < 400 and location:
                target = urljoin(url, location)
                target_match = WAYBACK_RE.match(target)
                original_target = target_match[2] if target_match else target
                if normalize_url(original_target) == normalize_url(WAYBACK_RE.match(url)[2]):
                    url = target  # another capture of the same URL
                    continue
                headers["location"] = original_target  # the site's own redirect
                body = b""
            else:
                body = await response.body()
            CACHE_DIR.mkdir(exist_ok=True)
            body_path.write_bytes(body)
            meta_path.write_text(json.dumps({"url": archive_url, "status": status, "headers": headers}))
            return status, headers, body
        return None

    async def fetch_once(self, route: Route, url: str):
        """A single rate-limited request to the Wayback Machine, with retries.

        Refused/reset connections and 429/5xx mean we're rate-limited or Wayback is
        struggling: all requests pause together. Other errors (stream reset,
        timeout...) are specific to this URL, e.g. a truncated archive record:
        retry it briefly on its own, then give up on it.
        """
        url_errors = 0
        attempt = 0
        while attempt < MAX_RETRIES:
            async with self.semaphore:
                async with self.interval_lock:
                    # Re-check after sleeping: a pause may have been set meanwhile.
                    while (wait := self.next_fetch - time.monotonic()) > 0:
                        await asyncio.sleep(wait)
                    self.next_fetch = time.monotonic() + MIN_FETCH_INTERVAL_S
                try:
                    response = await route.fetch(
                        url=url,
                        headers={**route.request.headers, "user-agent": USER_AGENT},
                        max_redirects=0,
                        timeout=FETCH_TIMEOUT_MS,
                    )
                    status = response.status
                    error = None
                except Exception as e:
                    if "closed" in str(e):
                        raise
                    status, error = None, e
                self.fetched += 1

            if status is not None and status not in (429, 500, 502, 503, 504):
                return response

            if error is not None and not any(s in str(error) for s in ("ECONNREFUSED", "ECONNRESET")):
                url_errors += 1
                reason = str(error).splitlines()[0]
                if url_errors > URL_ERROR_RETRIES:
                    print(f"   .. {reason} for {url}; giving up on it")
                    return None
                print(f"   .. {reason} for {url}; retrying")
                await asyncio.sleep(URL_ERROR_DELAY_S)
                continue

            delay = RETRY_BASE_DELAY_S * 2**attempt
            attempt += 1
            resume = time.monotonic() + delay
            if resume > self.next_fetch:
                self.next_fetch = resume
                reason = f"HTTP {status}" if status else str(error).splitlines()[0]
                print(f"   .. {reason} for {url}; pausing all requests for {delay}s")
        return None


async def screenshot_site(browser, router: WaybackRouter, site: dict, output: Path) -> None:
    context = await browser.new_context(
        viewport=VIEWPORT,
        device_scale_factor=1,
        locale="cs-CZ",
        timezone_id="Europe/Prague",
    )
    try:
        await context.route("**/*", router.handler(site["timestamp"]))
        page = await context.new_page()
        page.on("popup", lambda popup: asyncio.ensure_future(popup.close()))
        failed_before = router.failed

        await page.goto(site["url"], wait_until="load", timeout=NAVIGATION_TIMEOUT_MS)
        try:
            await page.wait_for_load_state("networkidle", timeout=NETWORK_IDLE_TIMEOUT_MS)
        except Exception:
            print("   (network did not go idle, capturing anyway)")

        has_flash = any([await safe_eval(frame, RUFFLE_CLEANUP_JS) for frame in page.frames])
        await page.wait_for_timeout(FLASH_SETTLE_MS if has_flash else STATIC_SETTLE_MS)
        for frame in page.frames:
            await safe_eval(frame, RUFFLE_CLEANUP_JS)

        output.parent.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=output, animations="allow")
        notes = []
        if has_flash:
            notes.append("Flash via Ruffle")
        if router.failed > failed_before:
            notes.append(f"{router.failed - failed_before} resources FAILED to load, consider re-taking")
        print(f"   saved {output}" + (f" ({'; '.join(notes)})" if notes else ""))
    finally:
        await context.close()


async def safe_eval(frame, js):
    try:
        return await frame.evaluate(js)
    except Exception:
        return None


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ids", nargs="*", type=int, help="only screenshot these website ids (implies --force)")
    parser.add_argument("--force", action="store_true", help="re-take existing screenshots")
    parser.add_argument("--headed", action="store_true", help="show the browser window")
    args = parser.parse_args()

    sites = load_sites()
    if args.ids:
        sites = [s for s in sites if s["id"] in args.ids]
        args.force = True

    ensure_ruffle()
    router = WaybackRouter()

    failures = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=not args.headed,
            args=[
                # Keep http:// pages on http:// (we route everything anyway).
                "--disable-features=HttpsUpgrades,HttpsFirstBalancedModeAutoEnable",
                # Some canon_urls are https:// while their 2000s pages load http:// scripts.
                "--allow-running-insecure-content",
                "--autoplay-policy=no-user-gesture-required",
                "--hide-scrollbars",
            ],
        )
        for i, site in enumerate(sites):
            output = OUTPUT_DIR / f"{site['id']}.png"
            manual = OUTPUT_DIR / f"{site['id']}_manual.png"
            if manual.is_file() and not args.ids:
                print(f"-- {site['id']} {site['key']}: has manual screenshot, skipping")
                continue
            if output.is_file() and not args.force:
                continue

            print(f"[{i + 1}/{len(sites)}] {site['id']} {site['key']}: {site['timestamp']} {site['url']}")
            try:
                await screenshot_site(browser, router, site, output)
            except Exception as e:
                print(f"!! failed: {str(e).splitlines()[0]}")
                failures.append(site)
        await browser.close()

    print(f"\n{router.fetched} requests made to the Wayback Machine.")
    if failures:
        print("Failed:", " ".join(str(s["id"]) for s in failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
