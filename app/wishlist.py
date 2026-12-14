"""Read a shared Amazon wishlist without signing in (standard library only)."""
import gzip
import html
import random
import re
import time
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
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    text = body.decode("utf-8", errors="replace")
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
    return {"site": site, "list_id": list_id, "name": name, "pages": pages, "items": items}
