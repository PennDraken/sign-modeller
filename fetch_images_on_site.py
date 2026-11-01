"""Find and download images referenced by a webpage."""
import os
import re
from html.parser import HTMLParser
from urllib.parse import parse_qsl, unquote, urldefrag, urljoin, urlparse
from urllib.request import Request, urlopen

USER_AGENT = "Mozilla/5.0 (compatible; sign-modeller/0.1)"
TIMEOUT = 15
MAX_PAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_BYTES = 25 * 1024 * 1024
IMAGE_LINK_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff")
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {f"{p}{i}" for p in ("COM", "LPT") for i in range(10)}

# Wikimedia thumbnails: /thumb/a/ab/Name.svg/120px-Name.svg.png -> /a/ab/Name.svg
_THUMB_RE = re.compile(r"/thumb(/.+)/\d+px-[^/]+$")
# WordPress style -300x200 and retina @2x suffixes before the extension.
_SIZE_SUFFIX_RE = re.compile(r"(?:[-_]\d+x\d+|@\d+(?:\.\d+)?x)(?=\.\w+$)")
_PX_RE = re.compile(r"/(\d+)px-[^/]+$")
_WXH_RE = re.compile(r"[-_](\d+)x\d+(?=\.\w+$)")
_SIZE_QUERY_KEYS = {"w", "h", "width", "height", "size", "resize", "fit", "quality", "q", "scale", "dpr"}
# MediaWiki file description pages (HTML) whose URLs end in an image extension.
_WIKI_FILE_PAGE_RE = re.compile(r"/(?:File|Image):", re.IGNORECASE)


def is_http_url(url):
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _read(url, max_bytes):
    """Return (data, charset, final_url), refusing non-http(s) URLs and oversized bodies."""
    if not is_http_url(url):
        raise ValueError(f"Unsupported URL: {url}")
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=TIMEOUT) as response:
        final_url = response.geturl()
        if not is_http_url(final_url):
            raise ValueError(f"Redirected to unsupported URL: {final_url}")
        length = response.headers.get("Content-Length", "")
        if length.isdigit() and int(length) > max_bytes:
            raise ValueError("Response too large")
        data = response.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("Response too large")
        return data, response.headers.get_content_charset() or "utf-8", final_url


def _parse_srcset(value):
    """Return [(url, descriptor)] where '2x' -> 2.0 and '480w' -> 480.0."""
    candidates = []
    for part in value.split(","):
        tokens = part.split()
        if not tokens:
            continue
        score = 1.0
        if len(tokens) > 1:
            try:
                score = float(tokens[1][:-1])
            except ValueError:
                pass
        candidates.append((tokens[0], score))
    return candidates


def resolution_key(url):
    """Key that is equal for URLs pointing to the same image at different resolutions."""
    parsed = urlparse(url)
    path = _SIZE_SUFFIX_RE.sub("", _THUMB_RE.sub(r"\1", unquote(parsed.path)))
    query = sorted(kv for kv in parse_qsl(parsed.query)
                   if kv[0].lower() not in _SIZE_QUERY_KEYS and not kv[0].lower().startswith("utm_"))
    # CDNs serve variants from sibling hosts (upload./thumb.wikimedia.org), so compare the base domain.
    domain = ".".join(parsed.netloc.lower().split(".")[-2:])
    return domain, path, tuple(query)


def _is_svg(url):
    return urlparse(url).path.lower().endswith(".svg")


def _rank(url):
    """Larger is better. URLs without a size marker are treated as originals."""
    parsed = urlparse(url)
    match = _PX_RE.search(parsed.path) or _WXH_RE.search(parsed.path)
    hint = int(match.group(1)) if match else 0
    if not hint:
        hint = next((int(v) for k, v in parse_qsl(parsed.query)
                     if k.lower() in ("w", "width") and v.isdigit()), 0)
    return not _is_svg(url), hint or float("inf")


class _ImageLinkParser(HTMLParser):
    """Collects candidate groups; each group holds variants of one element as (url, descriptor)."""

    def __init__(self):
        super().__init__()
        self.groups = []
        self.base = None

    def handle_starttag(self, tag, attrs):
        a = {k: v for k, v in attrs if v}
        if tag == "base" and "href" in a and self.base is None:
            self.base = a["href"]
        elif tag in ("img", "source"):
            group = [(a[key], 0.0) for key in ("src", "data-src", "data-original", "data-lazy-src") if key in a]
            for key in ("srcset", "data-srcset"):
                if key in a:
                    group.extend(_parse_srcset(a[key]))
            if group:
                self.groups.append(group)
        elif tag == "a" and "href" in a:
            path = urlparse(a["href"]).path
            if path.lower().endswith(IMAGE_LINK_EXTS) and not _WIKI_FILE_PAGE_RE.search(path):
                self.groups.append([(a["href"], 0.0)])
        elif tag == "meta" and "content" in a:
            if (a.get("property") or a.get("name")) in ("og:image", "twitter:image"):
                self.groups.append([(a["content"], 0.0)])


def find_image_urls(page_url, skip_resolution_duplicates=False):
    """Return unique absolute image URLs referenced by the page, in document order.

    With skip_resolution_duplicates, only the largest variant of each image is returned.
    """
    data, charset, final_url = _read(page_url, MAX_PAGE_BYTES)
    try:
        html = data.decode(charset, errors="replace")
    except LookupError:
        html = data.decode("utf-8", errors="replace")

    parser = _ImageLinkParser()
    parser.feed(html)
    parser.close()
    base = urljoin(final_url, parser.base) if parser.base else final_url

    groups = []
    for group in parser.groups:
        resolved = []
        for raw, score in group:
            raw = raw.strip()
            if not raw or raw.startswith("data:"):
                continue
            url = urldefrag(urljoin(base, raw))[0]
            if is_http_url(url):
                resolved.append((url, score))
        if resolved:
            groups.append(resolved)

    if not skip_resolution_duplicates:
        return list(dict.fromkeys(url for group in groups for url, _ in group))

    best = {}
    for group in groups:
        url = max(group, key=lambda c: (not _is_svg(c[0]), c[1]))[0]
        key = resolution_key(url)
        if key not in best or _rank(url) > _rank(best[key]):
            best[key] = url
    return list(dict.fromkeys(best.values()))


def download_image(url):
    return _read(url, MAX_IMAGE_BYTES)[0]


def _safe_filename(url, ext):
    name = unquote(os.path.basename(urlparse(url).path))
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.splitext(name)[0]).strip("._")[:80] or "image"
    if stem.upper() in _RESERVED_NAMES:
        stem = "_" + stem
    return stem + ext


def save_images(images, dest_dir):
    """Save (url, data, ext) tuples into dest_dir without overwriting. Returns saved paths."""
    os.makedirs(dest_dir, exist_ok=True)
    saved = []
    for url, data, ext in images:
        stem, ext = os.path.splitext(_safe_filename(url, ext))
        path = os.path.join(dest_dir, stem + ext)
        n = 1
        while os.path.exists(path):
            path = os.path.join(dest_dir, f"{stem}_{n}{ext}")
            n += 1
        with open(path, "xb") as f:
            f.write(data)
        saved.append(path)
    return saved
