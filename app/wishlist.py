"""Read a shared Amazon wishlist without signing in (standard library only)."""
import gzip
import html
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36")


# The only hosts the tracker will ever contact (as https://www.<site>).
SITES = {"amazon.es", "amazon.com", "amazon.co.uk", "amazon.de", "amazon.fr", "amazon.it",
         "amazon.nl", "amazon.se", "amazon.pl", "amazon.com.be"}


def check_site(site):
    if site not in SITES:
        raise ValueError("Unsupported Amazon site: %s (allowed: %s)" % (site, ", ".join(sorted(SITES))))
    return site


class BlockedError(Exception):
    """Amazon answered with a CAPTCHA / robot check instead of the list."""


class FetchError(Exception):
    """Amazon kept refusing the page (HTTP 503/429), also after a retry."""


# Amazon answers 503 (sometimes 429) when it thinks a client looks automated. Usually it's
# a short-lived refusal, so wait a little and try once more before failing the check.
RETRY_STATUSES = (429, 503)
RETRY_DELAY = (60, 120)  # seconds


def describe_page(text):
    """A short, log-safe description of what kind of page Amazon sent."""
    if not text:
        return "empty page"
    if "validateCaptcha" in text or "api-services-support@amazon" in text or "Robot Check" in text:
        return "robot check page"
    if 'name="signIn"' in text or 'id="ap_email"' in text:
        return "sign-in page"
    if 'id="profile-list-name"' in text:
        return "list page with no items"
    title = attr(text, r"<title[^>]*>(.*?)</title>") or ""
    title = re.sub(r"[^\w .,:;!?()&'/-]", "", re.sub(r"<[^>]*>", "", title))[:50]
    return "unrecognised page (%d KB, title '%s')" % (len(text) // 1024, title)


def _body(r):
    body = r.read()
    headers = getattr(r, "headers", None) or getattr(r, "hdrs", None) or {}
    if headers.get("Content-Encoding") == "gzip":
        body = gzip.decompress(body)
    return body.decode("utf-8", errors="replace")


def parse_list_ref(ref, default_site="amazon.es"):
    """Return (list_id, site) from a wishlist URL or a bare list ID."""
    ref = ref.strip()
    m = re.search(r"/ls/([A-Z0-9]+)", ref)
    list_id = m.group(1) if m else ref
    if not re.fullmatch(r"[A-Z0-9]{8,20}", list_id):
        raise ValueError("Not a wishlist URL or list ID: %s" % ref)
    if ref == list_id:
        return list_id, check_site(default_site)
    # Take the site from the URL's real host name, never from elsewhere in the text.
    host = urllib.parse.urlsplit(ref if "://" in ref else "https://" + ref).hostname or ""
    return list_id, check_site(host[4:] if host.startswith("www.") else host)


def fetch(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip",
    })
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                text = _body(r)
            break
        except urllib.error.HTTPError as e:
            if e.code not in RETRY_STATUSES:
                raise
            try:
                kind = describe_page(_body(e))
            except Exception:  # unreadable error body
                kind = "unreadable page"
            if attempt == 2:
                raise FetchError("HTTP %d from Amazon, also after a retry (%s)" % (e.code, kind))
            time.sleep(random.uniform(*RETRY_DELAY))
    if "validateCaptcha" in text or "api-services-support@amazon" in text:
        raise BlockedError(url)
    return text


def attr(block, pattern):
    m = re.search(pattern, block, re.S)
    return html.unescape(m.group(1)).strip() if m else None


def parse_items(page):
    items = []
    # Each wishlist item is an <li data-id="LIST" data-itemId="..."> element.
    for block in re.split(r'(?=<li data-id=")', page)[1:]:
        item_id = attr(block, r'data-itemId="([^"]+)"')
        if not item_id:
            continue
        price = attr(block, r'data-price="([^"]*)"')
        try:
            price = float(price)
            if price != price or price in (float("inf"), float("-inf")):
                price = None  # no price shown (unavailable)
        except (TypeError, ValueError):
            price = None
        items.append({
            "item_id": item_id,
            "asin": attr(block, r'ASIN:([A-Z0-9]{10})'),
            "title": attr(block, r'id="itemName_[^"]+"[^>]*title="([^"]*)"'),
            "price": price,
            "image": attr(block, r'id="itemImage_[^"]+".*?<img[^>]*src="([^"]+)"'),
        })
    return items


def read_list(list_id, site="amazon.es"):
    base = "https://www." + check_site(site)
    page = fetch("{}/hz/wishlist/ls/{}".format(base, list_id))
    name = attr(page, r'id="profile-list-name"[^>]*>([^<]*)<') or list_id
    items = parse_items(page)
    first_page = page
    pages = 1
    # Amazon loads long lists in chunks; follow the "show more" link until it's gone.
    while pages < 50:
        more = attr(page, r'name="showMoreUrl" value="([^"]+)"') or \
               attr(page, r'"showMoreUrl":"([^"]+)"')
        if not more or 'id="endOfListMarker"' in page:
            break
        if not more.startswith("/") or more.startswith("//"):
            break  # only follow links on the same site
        time.sleep(random.uniform(1.5, 3.5))
        page = fetch(base + more.replace("\\u0026", "&"))
        new = parse_items(page)
        if not new:
            break
        items.extend(new)
        pages += 1
    data = {"site": site, "list_id": list_id, "name": name, "pages": pages, "items": items}
    if not items:
        data["page_kind"] = describe_page(first_page)  # what came back instead, for the logs
    return data
