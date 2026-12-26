"""Production-oriented Selenium WebDriver scraper.

Extracts the page title, headings, cleaned main content, and unique HTTP(S)
links from a target URL while excluding scripts, styles, and image assets/URLs.

Requires ``selenium`` (Selenium 4+ uses built-in Selenium Manager to resolve
drivers automatically) and either Chrome/Chromium or Firefox installed locally:

    uv add selenium
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import ipaddress
import logging
import re
import shutil
import socket
from typing import Any, Literal
from urllib.parse import urljoin, urlparse, urlunparse

logger = logging.getLogger(__name__)

BrowserName = Literal["auto", "chrome", "firefox"]

ALLOWED_SCHEMES = frozenset({"http", "https"})

IMAGE_EXTENSIONS = frozenset(
    {
        ".avif",
        ".bmp",
        ".gif",
        ".ico",
        ".jfif",
        ".jpeg",
        ".jpg",
        ".pjpeg",
        ".pjp",
        ".png",
        ".svg",
        ".svgz",
        ".tif",
        ".tiff",
        ".webp",
    }
)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_DATA_IMAGE_RE = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]+")
_MULTI_SPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_NAT64_WELL_KNOWN_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")

# Executed against the live, HTML5-parsed DOM so innerText respects visibility.
# Scripts, styles, images, and embeds are stripped before reading main content;
# headings and links are captured beforehand so header/nav links are preserved.
_EXTRACT_SCRIPT = r"""
const EXCLUDE_ALWAYS = [
  "script", "style", "noscript", "img", "picture", "source",
  "svg", "canvas", "iframe", "video", "audio", "object",
  "embed", "template"
].join(",");

const EXCLUDE_FALLBACK_BOILERPLATE = "nav,footer,aside";

const title = (document.title || "").trim();

const headings = [];
const seenHeadings = new Set();
for (const el of document.querySelectorAll("h1, h2, h3, h4, h5, h6")) {
  if (el.closest("script,style,noscript,template,svg")) continue;
  const text = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
  if (text && !seenHeadings.has(text)) {
    seenHeadings.add(text);
    headings.push(text);
  }
}

const rawLinks = [];
for (const anchor of document.querySelectorAll("a[href]")) {
  if (anchor.closest("script,style,noscript,template,svg")) continue;
  const href = anchor.getAttribute("href");
  if (href) {
    rawLinks.push(href.trim());
  }
}

function pickContentRoot() {
  const main = document.querySelector("main");
  if (main && (main.innerText || "").trim().length > 0) {
    return { root: main, usedBodyFallback: false };
  }
  const roleMain = document.querySelector('[role="main"]');
  if (roleMain && (roleMain.innerText || "").trim().length > 0) {
    return { root: roleMain, usedBodyFallback: false };
  }
  const articles = Array.from(document.querySelectorAll("article"));
  if (articles.length > 0) {
    let best = articles[0];
    let bestLen = (best.innerText || "").trim().length;
    for (let i = 1; i < articles.length; i++) {
      const len = (articles[i].innerText || "").trim().length;
      if (len > bestLen) {
        best = articles[i];
        bestLen = len;
      }
    }
    if (bestLen > 0) {
      return { root: best, usedBodyFallback: false };
    }
  }
  return { root: document.body, usedBodyFallback: true };
}

const { root, usedBodyFallback } = pickContentRoot();
let content = "";

if (root) {
  for (const el of root.querySelectorAll(EXCLUDE_ALWAYS)) {
    el.remove();
  }
  if (usedBodyFallback) {
    for (const el of root.querySelectorAll(EXCLUDE_FALLBACK_BOILERPLATE)) {
      el.remove();
    }
  }
  content = (root.innerText || root.textContent || "").trim();
}

return {
  url: window.location.href,
  title,
  headings,
  content,
  links: rawLinks,
};
"""


class ScraperError(Exception):
    """Base exception for web scraper failures."""


class InvalidURLError(ScraperError):
    """Raised when a URL is malformed, unsupported, or resolves to a blocked IP."""


class ScraperTimeoutError(ScraperError):
    """Raised when loading or extracting content from a page times out."""


class BrowserUnavailableError(ScraperError):
    """Raised when Selenium or a supported browser binary cannot be found."""


@dataclass(frozen=True, slots=True)
class ScrapedPage:
    """Structured result returned by :func:`scrape_website`."""

    url: str
    title: str
    headings: list[str]
    content: str
    links: list[str]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


def validate_url(url: str, *, allow_private_ips: bool = False) -> str:
    """Validate and normalize an HTTP(S) URL.

    Raises:
        InvalidURLError: If the URL lacks a valid HTTP(S) scheme/host or
            resolves to a non-public IP address when ``allow_private_ips`` is
            ``False``.
        ScraperError: If DNS resolution fails for the hostname.
    """
    if not isinstance(url, str):
        raise InvalidURLError("URL must be a string.")

    cleaned = url.strip()
    if not cleaned:
        raise InvalidURLError("URL cannot be empty.")

    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise InvalidURLError(
            f"Unsupported URL scheme {scheme!r}; only 'http' and 'https' are allowed."
        )
    if not parsed.hostname:
        raise InvalidURLError(f"URL is missing a valid hostname: {cleaned!r}")

    if not allow_private_ips:
        _ensure_public_host(parsed.hostname, parsed.port or (443 if scheme == "https" else 80))

    normalized = parsed._replace(scheme=scheme, fragment="")
    return urlunparse(normalized)


def _is_public_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True only for publicly routable IPs, safely unwrapping NAT64/mapped IPv4."""
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        elif ip_obj in _NAT64_WELL_KNOWN_PREFIX:
            ip_obj = ipaddress.IPv4Address(int(ip_obj) & 0xFFFFFFFF)

    return ip_obj.is_global and not (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _ensure_public_host(hostname: str, port: int) -> None:
    """Guard against SSRF by blocking private, loopback, and reserved IPs."""
    try:
        addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ScraperError(f"Could not resolve hostname {hostname!r}: {exc}") from exc

    for _, _, _, _, sockaddr in addr_info:
        ip_str = sockaddr[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if not _is_public_ip(ip_obj):
            raise InvalidURLError(
                f"Refusing to scrape non-public IP address {ip_str} for host {hostname!r}."
            )


def _is_image_url(url: str) -> bool:
    """Return True if a URL path ends with a known image file extension."""
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in IMAGE_EXTENSIONS)


def _extract_clean_links(raw_links: list[str], base_url: str) -> list[str]:
    """Resolve, filter, and deduplicate discovered links.

    Excludes non-HTTP(S) schemes (``javascript:``, ``mailto:``, ``tel:``,
    ``data:``), fragment-only anchors, and URLs pointing to image files.
    """
    seen: set[str] = set()
    cleaned_links: list[str] = []

    for raw in raw_links:
        if not isinstance(raw, str):
            continue
        href = raw.strip()
        if not href or href.startswith("#"):
            continue

        absolute = urljoin(base_url, href)
        parsed = urlparse(absolute)
        scheme = parsed.scheme.lower()
        if scheme not in ALLOWED_SCHEMES or not parsed.netloc:
            continue

        normalized = urlunparse(parsed._replace(scheme=scheme, fragment=""))
        if _is_image_url(normalized) or normalized in seen:
            continue

        seen.add(normalized)
        cleaned_links.append(normalized)

    return cleaned_links


def _clean_text(text: str, *, max_chars: int | None = None) -> str:
    """Normalize whitespace and strip inline base64 image data URIs."""
    if not text:
        return ""

    without_data_images = _DATA_IMAGE_RE.sub("", text)
    lines = [_MULTI_SPACE_RE.sub(" ", line).strip() for line in without_data_images.splitlines()]
    normalized = _MULTI_NEWLINE_RE.sub("\n\n", "\n".join(lines)).strip()

    if max_chars is not None and max_chars >= 0 and len(normalized) > max_chars:
        return normalized[:max_chars].rstrip()
    return normalized


def _resolve_browser(browser: BrowserName) -> Literal["chrome", "firefox"]:
    """Pick an installed browser binary matching the requested preference."""
    if browser == "chrome":
        if not any(shutil.which(name) for name in ("google-chrome", "chromium", "chromium-browser")):
            raise BrowserUnavailableError("Chrome/Chromium binary was not found on PATH.")
        return "chrome"

    if browser == "firefox":
        if not shutil.which("firefox"):
            raise BrowserUnavailableError("Firefox binary was not found on PATH.")
        return "firefox"

    if any(shutil.which(name) for name in ("google-chrome", "chromium", "chromium-browser")):
        return "chrome"
    if shutil.which("firefox"):
        return "firefox"

    raise BrowserUnavailableError(
        "No supported browser found on PATH. Install Google Chrome, Chromium, or Firefox."
    )


def _build_driver(
    *,
    browser: BrowserName,
    headless: bool,
    page_load_timeout: float,
    user_agent: str | None,
) -> Any:
    """Create and configure a Selenium WebDriver instance."""
    try:
        from selenium import webdriver
    except ImportError as exc:
        raise BrowserUnavailableError(
            "The 'selenium' package is not installed. Install it with: uv add selenium"
        ) from exc

    chosen = _resolve_browser(browser)
    ua = user_agent or DEFAULT_USER_AGENT
    logger.debug("Initializing %s WebDriver (headless=%s)", chosen, headless)

    if chosen == "chrome":
        options = webdriver.ChromeOptions()
        options.page_load_strategy = "eager"
        if headless:
            options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--disable-extensions")
        options.add_argument("--disable-notifications")
        options.add_argument("--blink-settings=imagesEnabled=false")
        options.add_argument("--window-size=1920,1080")
        options.add_argument(f"--user-agent={ua}")
        options.add_experimental_option(
            "prefs",
            {"profile.managed_default_content_settings.images": 2},
        )
        driver = webdriver.Chrome(options=options)
    else:
        options = webdriver.FirefoxOptions()
        options.page_load_strategy = "eager"
        if headless:
            options.add_argument("-headless")
        options.set_preference("permissions.default.image", 2)
        options.set_preference("dom.webnotifications.enabled", False)
        options.set_preference("general.useragent.override", ua)
        driver = webdriver.Firefox(options=options)

    driver.set_page_load_timeout(page_load_timeout)
    return driver


def scrape_website(
    url: str,
    *,
    headless: bool = True,
    page_load_timeout: float = 30.0,
    wait_timeout: float = 10.0,
    max_content_chars: int | None = None,
    browser: BrowserName = "auto",
    allow_private_ips: bool = False,
    user_agent: str | None = None,
) -> ScrapedPage:
    """Scrape title, headings, main content, and links from a webpage.

    Uses Selenium WebDriver in headless mode by default, blocks image loading,
    strips scripts/styles/images/embeds from extracted content, and returns all
    discovered HTTP(S) non-image links in a separate list.

    Args:
        url: Target website URL (must use ``http`` or ``https``).
        headless: Run the browser without a visible UI window.
        page_load_timeout: Max seconds to wait for initial page navigation.
        wait_timeout: Max seconds to wait for the DOM body to become ready.
        max_content_chars: Optional maximum length for extracted ``content``.
        browser: Browser to launch (``"auto"``, ``"chrome"``, or ``"firefox"``).
        allow_private_ips: Set ``True`` only when intentionally scraping local
            or private-network targets. Defaults to ``False`` for SSRF safety.
        user_agent: Optional custom User-Agent header string.

    Returns:
        A :class:`ScrapedPage` containing ``url``, ``title``, ``headings``,
        ``content``, and ``links``.

    Raises:
        InvalidURLError: On invalid scheme/host or blocked non-public IP.
        BrowserUnavailableError: When Selenium or a browser binary is missing.
        ScraperTimeoutError: When page loading exceeds ``page_load_timeout``.
        ScraperError: On DNS, WebDriver, or unexpected extraction errors.
    """
    if page_load_timeout <= 0:
        raise ValueError("page_load_timeout must be greater than 0.")
    if wait_timeout < 0:
        raise ValueError("wait_timeout must be non-negative.")
    if max_content_chars is not None and max_content_chars < 0:
        raise ValueError("max_content_chars must be non-negative.")

    target_url = validate_url(url, allow_private_ips=allow_private_ips)
    driver = _build_driver(
        browser=browser,
        headless=headless,
        page_load_timeout=page_load_timeout,
        user_agent=user_agent,
    )

    try:
        from selenium.common.exceptions import TimeoutException, WebDriverException
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait
    except Exception:
        driver.quit()
        raise

    try:
        logger.info("Scraping URL: %s", target_url)
        try:
            driver.get(target_url)
        except TimeoutException as exc:
            raise ScraperTimeoutError(
                f"Timed out loading {target_url} after {page_load_timeout}s."
            ) from exc

        if wait_timeout > 0:
            wait = WebDriverWait(driver, wait_timeout)
            try:
                wait.until(EC.presence_of_element_located((By.TAG_NAME, "body")))
                wait.until(
                    lambda d: d.execute_script("return document.readyState")
                    in ("interactive", "complete")
                )
            except TimeoutException:
                # Proceed with whatever DOM rendered rather than failing solely on slow trackers.
                logger.warning("Timed out waiting for full readiness on %s", target_url)

        final_url = validate_url(
            driver.current_url or target_url,
            allow_private_ips=allow_private_ips,
        )

        raw_data = driver.execute_script(_EXTRACT_SCRIPT) or {}
        title = _clean_text(raw_data.get("title", "")).replace("\n", " ")
        headings: list[str] = []
        seen_headings: set[str] = set()
        for h in raw_data.get("headings", []):
            cleaned = re.sub(r"\s+", " ", _clean_text(h)).strip()
            if cleaned and cleaned not in seen_headings:
                seen_headings.add(cleaned)
                headings.append(cleaned)
        content = _clean_text(
            raw_data.get("content", ""),
            max_chars=max_content_chars,
        )
        links = _extract_clean_links(raw_data.get("links", []), base_url=final_url)

        return ScrapedPage(
            url=final_url,
            title=title,
            headings=headings,
            content=content,
            links=links,
        )

    except (InvalidURLError, ScraperTimeoutError):
        raise
    except WebDriverException as exc:
        raise ScraperError(f"WebDriver error while scraping {target_url}: {exc}") from exc
    finally:
        try:
            driver.quit()
        except Exception:  # pragma: no cover - best-effort cleanup
            logger.exception("Failed to quit WebDriver cleanly.")
