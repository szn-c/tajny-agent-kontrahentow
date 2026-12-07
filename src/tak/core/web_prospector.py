"""Live Polish construction contractor web prospector and contact enricher."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import random
import re
import socket
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse

import httpx
from lxml import html as lhtml

from tak.core.ai_harness import (
    DISSOLVED_MARKERS,
    EXECUTION_SIGNALS,
    NOISE_DOMAINS,
    POLISH_VOIVODESHIPS,
    ContractorSearchHarness,
    ProspectionBrief,
    resolve_trade_info,
)
from tak.core.contractor_service import ContractorService
from tak.core.registry_client import (
    InvalidIdentifierError,
    RegistryClient,
    RegistryRateLimitError,
    RegistryUnavailableError,
    normalize_and_validate_krs,
    normalize_and_validate_nip,
)
from tak.db import get_connection, init_db
from tak.settings import AppSettings

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8",
}

MAX_HTML_BYTES = 1_500_000

DIRECTORY_DOMAINS: frozenset[str] = frozenset(
    {
        "aleo.com",
        "panoramafirm.pl",
        "pkt.pl",
        "firmy.net",
        "oferteo.pl",
        "biznesfinder.pl",
        "cylex-polska.pl",
        "zumi.pl",
    }
)

KRS_DOMAINS: frozenset[str] = frozenset(
    {
        "rejestr.io",
        "bizraport.pl",
        "krs-pobierz.pl",
        "imsig.pl",
        "ekrs.ms.gov.pl",
        "krs-online.com.pl",
    }
)

SOFT_NOISE_URL_PATTERNS: tuple[str, ...] = (
    "/zlece-",
    "/zlecenia/",
    "/ogloszenia/",
    "/praca/",
    "/oferty-pracy",
    "/blog/",
    "/artykul/",
    "/poradnik/",
    "/wiadomosci/",
)

KRS_SUBPAGE_SUFFIXES: tuple[str, ...] = (
    "/akta",
    "/historia",
    "/powiazania",
    "/zarzad",
    "/wspolnicy",
    "/sprawozdania",
)

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,12}\b")
NIP_LABELED_RE = re.compile(
    r"(?:NIP|Tax\s*ID)\s*[:\-#]?\s*(?:PL\s*)?([0-9][0-9\-\s]{8,14}[0-9])",
    re.IGNORECASE,
)
NIP_FALLBACK_RE = re.compile(r"\b(?:PL)?(\d{3}[-\s]?\d{3}[-\s]?\d{2}[-\s]?\d{2}|\d{10})\b")
KRS_LABELED_RE = re.compile(r"\bKRS\s*[:\-#]?\s*(\d{4,10})\b", re.IGNORECASE)
KRS_URL_RE = re.compile(r"/(?:krs)/(\d{4,10})(?:/|$)", re.IGNORECASE)
REGON_LABELED_RE = re.compile(r"\bREGON\s*[:\-#]?\s*(\d{9}|\d{14})\b", re.IGNORECASE)
PHONE_RE = re.compile(
    r"(?<!\d)(?:\+48[\s\-]?)?(?:\(\d{2}\)\s*|\d{2,3}[\s\-])?\d{3}[\s\-]\d{2,3}[\s\-]\d{2,3}(?!\d)"
)
POSTAL_CITY_RE = re.compile(
    r"\b\d{2}-\d{3}\s+([A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźżA-ZĄĆĘŁŃÓŚŹŻ\-]{2,30}(?:\s+[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż\-]{2,20})?)"
)

ANTI_BOT_MARKERS: tuple[str, ...] = (
    "anubis_challenge",
    "anubis_version",
    "cf-browser-verification",
    "checking your browser before accessing",
    "verify you are human",
    "g-recaptcha",
    "h-captcha",
    "turnstile",
)

JUNK_EMAIL_DOMAINS: tuple[str, ...] = (
    "example.com",
    "example.org",
    "sentry.io",
    "wixpress.com",
    "w3.org",
    "schema.org",
    "wordpress.org",
)
IMAGE_OR_ASSET_TLDS: tuple[str, ...] = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".css",
    ".js",
)

PRIORITY_EMAIL_PREFIXES: tuple[str, ...] = (
    "oferty",
    "oferta",
    "wyceny",
    "wycena",
    "przetargi",
    "kosztorysy",
    "biuro",
    "kontakt",
    "sekretariat",
)


def _registered_domain(url_or_host: str) -> str:
    parsed = urlparse(url_or_host if "://" in url_or_host else f"https://{url_or_host}")
    host = (parsed.hostname or "").lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def _decode_ddg_url(href: str) -> str:
    raw = (href or "").strip()
    if not raw:
        return ""
    if raw.startswith("//"):
        raw = "https:" + raw
    parsed = urlparse(raw)
    if "duckduckgo.com" in (parsed.hostname or "") and parsed.path.startswith("/l/"):
        qs = parse_qs(parsed.query)
        if "uddg" in qs and qs["uddg"]:
            return unquote(qs["uddg"][0])
    if "uddg=" in raw:
        qs = parse_qs(parsed.query)
        if "uddg" in qs and qs["uddg"]:
            return unquote(qs["uddg"][0])
    return raw


def _is_noise_result(url: str) -> bool:
    domain = _registered_domain(url)
    if not domain:
        return True
    if domain in NOISE_DOMAINS or any(domain.endswith(f".{nd}") for nd in NOISE_DOMAINS):
        return True
    lowered_url = url.lower()
    return any(pat in lowered_url for pat in SOFT_NOISE_URL_PATTERNS)


def _canonicalize_krs_url(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if "rejestr.io" in host or "bizraport.pl" in host:
        path = parsed.path.rstrip("/")
        for suffix in KRS_SUBPAGE_SUFFIXES:
            if path.lower().endswith(suffix):
                trimmed = path[: -len(suffix)]
                return f"{parsed.scheme}://{parsed.netloc}{trimmed}"
    return url


def _extract_valid_nips(text: str) -> list[str]:
    found: list[str] = []
    for regex in (NIP_LABELED_RE, NIP_FALLBACK_RE):
        for match in regex.finditer(text or ""):
            raw = match.group(1)
            try:
                norm = normalize_and_validate_nip(raw)
            except InvalidIdentifierError:
                continue
            if norm not in found:
                found.append(norm)
    return found


def _extract_krs_numbers(text: str, url: str = "") -> list[str]:
    found: list[str] = []
    for m in KRS_URL_RE.finditer(url or ""):
        try:
            norm = normalize_and_validate_krs(m.group(1))
            if norm not in found:
                found.append(norm)
        except InvalidIdentifierError:
            pass
    for m in KRS_LABELED_RE.finditer(text or ""):
        try:
            norm = normalize_and_validate_krs(m.group(1))
            if norm not in found:
                found.append(norm)
        except InvalidIdentifierError:
            pass
    return found


def _extract_regon(text: str) -> str:
    m = REGON_LABELED_RE.search(text or "")
    return m.group(1) if m else ""


def _rank_emails(emails: list[str]) -> list[str]:
    cleaned: list[str] = []
    for raw in emails:
        addr = raw.strip().strip(".,;:<>\"'()[]{}").lower()
        if not addr or "@" not in addr:
            continue
        if any(addr.endswith(ext) for ext in IMAGE_OR_ASSET_TLDS):
            continue
        domain = addr.split("@", 1)[1]
        if any(junk in domain for junk in JUNK_EMAIL_DOMAINS):
            continue
        if addr not in cleaned:
            cleaned.append(addr)

    def _score_email(addr: str) -> tuple[int, str]:
        local = addr.split("@", 1)[0]
        for idx, prefix in enumerate(PRIORITY_EMAIL_PREFIXES):
            if local == prefix or local.startswith(prefix):
                return (idx, addr)
        return (100, addr)

    return sorted(cleaned, key=_score_email)


def _extract_emails(text: str, html_doc: lhtml.HtmlElement | None = None) -> list[str]:
    raw_emails = EMAIL_RE.findall(text or "")
    if html_doc is not None:
        xpath_mailto = (
            "//a[starts-with(translate(@href, 'MAILTO', 'mailto'), 'mailto:')]/@href"
        )
        for href in html_doc.xpath(xpath_mailto):
            addr = unquote(str(href)[7:].split("?", 1)[0]).strip()
            if addr:
                raw_emails.append(addr)
    return _rank_emails(raw_emails)


def _extract_phones(text: str, html_doc: lhtml.HtmlElement | None = None) -> list[str]:
    candidates: list[str] = []
    if html_doc is not None:
        xpath_tel = "//a[starts-with(translate(@href, 'TEL', 'tel'), 'tel:')]/@href"
        for href in html_doc.xpath(xpath_tel):
            val = unquote(str(href)[4:]).strip()
            if val:
                candidates.append(val)
    for m in PHONE_RE.finditer(text or ""):
        candidates.append(m.group(0).strip())

    out: list[str] = []
    seen_digits: set[str] = set()
    for raw in candidates:
        digits = re.sub(r"\D", "", raw)
        if digits.startswith("48") and len(digits) == 11:
            digits = digits[2:]
        if len(digits) != 9:
            continue
        # Reject suspicious uniform or year-like numbers
        if len(set(digits)) <= 2:
            continue
        if digits in seen_digits:
            continue
        seen_digits.add(digits)
        formatted = f"+48 {digits[:3]} {digits[3:6]} {digits[6:]}"
        out.append(formatted)
    return out


def _clean_company_title(title: str) -> str:
    cleaned = " ".join((title or "").split())
    if not cleaned:
        return ""
    # Strip common portal/SEO suffixes
    for sep in (" | ", " • ", " - ", " — "):
        if sep in cleaned:
            head, tail = cleaned.split(sep, 1)
            tail_low = tail.lower()
            if any(
                kw in tail_low
                for kw in (
                    "aleo",
                    "rejestr.io",
                    "bizraport",
                    "panorama firm",
                    "pkt.pl",
                    "oferteo",
                    "bezpłatna wycena",
                    "nip",
                    "krs",
                )
            ):
                cleaned = head.strip()
    cleaned = re.sub(r"^(?:Firma|Wykonawca)\s+", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned[:160]


def _classify_result_type(url: str) -> str:
    domain = _registered_domain(url)
    if any(domain == d or domain.endswith(f".{d}") for d in KRS_DOMAINS):
        return "krs_profile"
    if any(domain == d or domain.endswith(f".{d}") for d in DIRECTORY_DOMAINS):
        lowered = url.lower()
        if "/szukaj" in lowered or "lista" in lowered or "/dolno" in lowered:
            return "directory_list"
        return "b2b_profile"
    return "contractor_site"


def _validate_public_http_url(url: str, resolve_dns: bool = True) -> str:
    raw = (url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Dozwolone są wyłącznie adresy http:// lub https://.")
    host = (parsed.hostname or "").lower().strip(".")
    if not host:
        raise ValueError("Nieprawidłowy adres URL (brak nazwy hosta).")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(
        (".local", ".internal", ".localhost")
    ):
        raise ValueError("Odmowa połączenia z adresem lokalnym / wewnętrznym.")

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if not ip_obj.is_global:
            raise ValueError("Odmowa połączenia z prywatnym lub zastrzeżonym adresem IP.")
        return raw

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, None)
        except socket.gaierror as exc:
            raise ValueError(f"Nie można rozwiązać nazwy domeny '{host}': {exc}") from exc
        for info in infos:
            addr_str = info[4][0]
            try:
                resolved_ip = ipaddress.ip_address(addr_str)
            except ValueError:
                continue
            if not resolved_ip.is_global:
                raise ValueError(
                    f"Domena '{host}' wskazuje na prywatny/lokalny adres IP ({addr_str})."
                )
    return raw


_DDG_BLOCK_MARKERS: tuple[str, ...] = (
    "anomaly-modal",
    "challenge-form",
    "bots use duckduckgo",
    "cc=botnet",
)


def _assert_ddg_not_blocked(resp: httpx.Response, variant: str) -> None:
    if resp.status_code == 202:
        raise RuntimeError(
            f"DuckDuckGo {variant} zablokował zapytanie (HTTP 202 / CAPTCHA)."
        )
    resp.raise_for_status()
    lowered = resp.text.lower()
    if any(marker in lowered for marker in _DDG_BLOCK_MARKERS):
        raise RuntimeError(
            f"DuckDuckGo {variant} zwrócił stronę weryfikacji anty-bot (CAPTCHA)."
        )


def search_ddgs(
    query: str, limit: int = 10, region: str = "pl-pl"
) -> list[dict[str, str]]:
    from ddgs import DDGS

    raw_items = DDGS(timeout=12).text(
        query,
        region=region,
        max_results=limit,
        backend="auto",
    )
    results: list[dict[str, str]] = []
    for item in raw_items or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("href") or item.get("url") or item.get("link") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        title = " ".join(str(item.get("title") or "").split())
        snippet = " ".join(str(item.get("body") or item.get("snippet") or "").split())
        results.append({"title": title, "url": url, "snippet": snippet})
        if len(results) >= limit:
            break
    return results


def search_duckduckgo_html(
    query: str, client: httpx.Client, limit: int = 10
) -> list[dict[str, str]]:
    resp = client.post(
        "https://html.duckduckgo.com/html/",
        data={"q": query, "kl": "pl-pl"},
    )
    _assert_ddg_not_blocked(resp, "HTML")
    doc = lhtml.fromstring(resp.text)
    nodes = doc.xpath(
        '//div[contains(concat(" ", normalize-space(@class), " "), " results_links ") '
        'and not(contains(@class, "result--ad"))]'
    )
    results: list[dict[str, str]] = []
    for node in nodes:
        anchors = node.xpath('.//a[contains(@class, "result__a")]')
        if not anchors:
            continue
        url = _decode_ddg_url(anchors[0].get("href", ""))
        if not url.startswith(("http://", "https://")):
            continue
        title = " ".join(anchors[0].text_content().split())
        snips = node.xpath('.//*[contains(@class, "result__snippet")]')
        snippet = " ".join(snips[0].text_content().split()) if snips else ""
        results.append({"title": title, "url": url, "snippet": snippet})
        if len(results) >= limit:
            break
    return results


def search_duckduckgo_lite(
    query: str, client: httpx.Client, limit: int = 10
) -> list[dict[str, str]]:
    resp = client.post(
        "https://lite.duckduckgo.com/lite/",
        data={"q": query, "kl": "pl-pl"},
    )
    _assert_ddg_not_blocked(resp, "Lite")
    doc = lhtml.fromstring(resp.text)
    anchors = doc.xpath('//a[contains(@class, "result-link")]')
    snippets = doc.xpath('//td[contains(@class, "result-snippet")]')
    results: list[dict[str, str]] = []
    for idx, anchor in enumerate(anchors):
        url = _decode_ddg_url(anchor.get("href", ""))
        if not url.startswith(("http://", "https://")):
            continue
        title = " ".join(anchor.text_content().split())
        snippet = " ".join(snippets[idx].text_content().split()) if idx < len(snippets) else ""
        results.append({"title": title, "url": url, "snippet": snippet})
        if len(results) >= limit:
            break
    return results


def search_serper(
    query: str, api_key: str, client: httpx.Client, limit: int = 10
) -> list[dict[str, str]]:
    resp = client.post(
        "https://google.serper.dev/search",
        headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
        json={"q": query, "gl": "pl", "hl": "pl", "num": limit},
    )
    resp.raise_for_status()
    data = resp.json()
    results: list[dict[str, str]] = []
    for item in data.get("organic") or []:
        url = str(item.get("link") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        results.append(
            {
                "title": str(item.get("title") or "").strip(),
                "url": url,
                "snippet": str(item.get("snippet") or "").strip(),
            }
        )
        if len(results) >= limit:
            break
    return results


def search_brave(
    query: str, api_key: str, client: httpx.Client, limit: int = 10
) -> list[dict[str, str]]:
    resp = client.get(
        "https://api.search.brave.com/res/v1/web/search",
        headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
        params={"q": query, "country": "PL", "search_lang": "pl", "count": limit},
    )
    resp.raise_for_status()
    data = resp.json()
    web_items = ((data.get("web") or {}).get("results")) or []
    results: list[dict[str, str]] = []
    for item in web_items:
        url = str(item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        results.append(
            {
                "title": str(item.get("title") or "").strip(),
                "url": url,
                "snippet": str(item.get("description") or "").strip(),
            }
        )
        if len(results) >= limit:
            break
    return results


def build_external_portal_links(brief: ProspectionBrief) -> list[dict[str, str]]:
    trade_info = resolve_trade_info(brief.trade_code, brief.trade_name)
    core = (brief.scope or "").strip() or trade_info["name"]
    region_parts = [p.strip() for p in (brief.city, brief.voivodeship) if p and p.strip()]
    region = " ".join(region_parts) or "Polska"

    google_q = f"{core} {region} wykonawca kontakt NIP"
    maps_q = f"{core} {region}"
    pf_k = quote_plus(core)
    pf_l = quote_plus(brief.city.strip() or brief.voivodeship.strip() or "Polska")
    rejestr_q = quote_plus(f"{core} {brief.city or ''}".strip())

    return [
        {
            "id": "google",
            "name": "Google",
            "category": "Wyszukiwarka",
            "url": f"https://www.google.com/search?hl=pl&gl=pl&q={quote_plus(google_q)}",
        },
        {
            "id": "google_maps",
            "name": "Google Maps",
            "category": "Lokalnie",
            "url": f"https://www.google.com/maps/search/?api=1&query={quote_plus(maps_q)}",
        },
        {
            "id": "oferteo",
            "name": "Oferteo (firmy)",
            "category": "Portal budowlany",
            "url": (
                "https://www.google.com/search?hl=pl&gl=pl&q="
                + quote_plus(f"site:oferteo.pl {core} {region} -inurl:zlece")
            ),
        },
        {
            "id": "panoramafirm",
            "name": "Panorama Firm",
            "category": "Katalog B2B",
            "url": f"https://panoramafirm.pl/szukaj?k={pf_k}&l={pf_l}",
        },
        {
            "id": "aleo",
            "name": "ALEO (ING)",
            "category": "Katalog B2B",
            "url": (
                "https://www.google.com/search?hl=pl&gl=pl&q="
                + quote_plus(f"site:aleo.com/pl/firma {core} {region}")
            ),
        },
        {
            "id": "pkt",
            "name": "PKT.pl",
            "category": "Katalog B2B",
            "url": (
                "https://www.google.com/search?hl=pl&gl=pl&q="
                + quote_plus(f"site:pkt.pl/firma {core} {region}")
            ),
        },
        {
            "id": "rejestr_io",
            "name": "Rejestr.io (KRS)",
            "category": "Rejestr KRS",
            "url": f"https://rejestr.io/?q={rejestr_q}",
        },
        {
            "id": "bizraport",
            "name": "Bizraport (KRS)",
            "category": "Rejestr KRS",
            "url": (
                "https://www.google.com/search?hl=pl&gl=pl&q="
                + quote_plus(f"site:bizraport.pl/krs {core} {region}")
            ),
        },
    ]


def _extract_jsonld_info(doc: lhtml.HtmlElement) -> dict[str, str]:
    out: dict[str, str] = {"name": "", "email": "", "phone": "", "city": "", "address": ""}
    scripts = doc.xpath('//script[@type="application/ld+json"]/text()')
    for raw_script in scripts:
        try:
            payload = json.loads(raw_script)
        except Exception:
            continue
        nodes = payload if isinstance(payload, list) else [payload]
        expanded: list[dict[str, Any]] = []
        for n in nodes:
            if isinstance(n, dict) and isinstance(n.get("@graph"), list):
                expanded.extend(item for item in n["@graph"] if isinstance(item, dict))
            elif isinstance(n, dict):
                expanded.append(n)
        for item in expanded:
            kind = str(item.get("@type") or "").lower()
            if not any(t in kind for t in ("organization", "localbusiness", "corporation")):
                continue
            if not out["name"] and item.get("name"):
                out["name"] = str(item["name"]).strip()
            if not out["email"] and item.get("email"):
                out["email"] = str(item["email"]).replace("mailto:", "").strip().lower()
            if not out["phone"] and item.get("telephone"):
                out["phone"] = str(item["telephone"]).strip()
            addr = item.get("address")
            if isinstance(addr, dict):
                if not out["city"] and addr.get("addressLocality"):
                    out["city"] = str(addr["addressLocality"]).strip()
                parts = [
                    str(addr.get(k) or "").strip()
                    for k in ("streetAddress", "postalCode", "addressLocality")
                    if addr.get(k)
                ]
                if parts and not out["address"]:
                    out["address"] = ", ".join(parts)
    return out


def _pick_subpage_links(doc: lhtml.HtmlElement, base_url: str) -> tuple[str, str]:
    base_domain = _registered_domain(base_url)
    contact_url = ""
    legal_url = ""
    for a in doc.xpath("//a[@href]"):
        href = str(a.get("href") or "").strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        full = urljoin(base_url, href)
        parsed = urlparse(full)
        if parsed.scheme not in {"http", "https"}:
            continue
        if _registered_domain(full) != base_domain:
            continue
        if full.rstrip("/") == base_url.rstrip("/"):
            continue
        low = (parsed.path + " " + " ".join(a.text_content().split())).lower()
        if not contact_url and any(tok in low for tok in ("kontakt", "contact")):
            contact_url = full
        elif not legal_url and any(
            tok in low
            for tok in ("polityka", "rodo", "o-firmie", "o firmie", "dane-firmy", "regulamin")
        ):
            legal_url = full
        if contact_url and legal_url:
            break
    return contact_url, legal_url


class WebProspector:
    """Multi-source contractor search engine with contact extraction and SQLite sync."""

    def __init__(
        self,
        db_path: Path,
        registry_client: RegistryClient | None = None,
        http_client: httpx.Client | None = None,
        ddgs_fn: Callable[..., list[dict[str, str]]] | None = None,
    ) -> None:
        self.db_path = db_path
        init_db(db_path)
        self.registry_client = registry_client or RegistryClient(db_path=db_path)
        self.contractor_svc = ContractorService(db_path)
        self.http_client = http_client
        self.ddgs_fn = ddgs_fn
        self.harness = ContractorSearchHarness(http_client=http_client)

    def _make_client(self, timeout: float = 10.0) -> tuple[httpx.Client, bool]:
        if self.http_client is not None:
            return self.http_client, False
        return (
            httpx.Client(headers=DEFAULT_HEADERS, follow_redirects=True, timeout=timeout),
            True,
        )

    def _load_existing_index(self) -> dict[str, dict[str, int]]:
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute("SELECT id, name, nip, krs, website FROM contractors").fetchall()
        finally:
            conn.close()
        by_nip: dict[str, int] = {}
        by_krs: dict[str, int] = {}
        by_domain: dict[str, int] = {}
        by_name: dict[str, int] = {}
        for r in rows:
            cid = int(r["id"])
            if r["nip"]:
                by_nip[str(r["nip"]).strip()] = cid
            if r["krs"]:
                by_krs[str(r["krs"]).strip().zfill(10)] = cid
            if r["website"]:
                dom = _registered_domain(str(r["website"]))
                if dom:
                    by_domain[dom] = cid
            if r["name"]:
                by_name[re.sub(r"\s+", " ", str(r["name"]).strip().lower())] = cid
        return {
            "nip": by_nip,
            "krs": by_krs,
            "domain": by_domain,
            "name": by_name,
        }

    def _score_candidate(
        self,
        candidate: dict[str, Any],
        brief: ProspectionBrief,
        match_keywords: list[str],
    ) -> tuple[int, list[str], list[str]]:
        score = 22
        reasons: list[str] = []
        warnings: list[str] = []

        result_type = candidate["result_type"]
        if result_type == "contractor_site":
            score += 24
            reasons.append("Własna strona internetowa wykonawcy")
        elif result_type == "b2b_profile":
            score += 14
            reasons.append("Profil w katalogu budowlanym / B2B")
        elif result_type == "krs_profile":
            score += 12
            reasons.append("Zweryfikowany profil rejestrowy KRS")
        else:
            score -= 10
            reasons.append("Strona zbiorcza / lista firm")

        haystack = f"{candidate['title']} {candidate['snippet']} {candidate['url']}".lower()

        matched_kw = [kw for kw in match_keywords if kw and kw in haystack]
        if matched_kw:
            kw_bonus = min(24, len(matched_kw) * 8)
            score += kw_bonus
            reasons.append(f"Zgodność branżowa: {', '.join(matched_kw[:3])}")

        if brief.scope:
            scope_tokens = [
                t for t in re.split(r"[\s,;/]+", brief.scope.lower()) if len(t) >= 4
            ]
            matched_scope = [t for t in scope_tokens if t in haystack]
            if matched_scope:
                score += min(16, len(matched_scope) * 8)
                reasons.append(f"Zakres: {', '.join(matched_scope[:3])}")

        exec_hits = [sig for sig in EXECUTION_SIGNALS if sig in haystack]
        if exec_hits:
            score += min(10, len(exec_hits) * 3)

        city_clean = (brief.city or "").strip().lower()
        woj_clean = (brief.voivodeship or "").strip().lower()
        if city_clean and city_clean in haystack:
            score += 14
            reasons.append(f"Lokalizacja: {brief.city.strip()}")
        elif woj_clean:
            woj_cities = POLISH_VOIVODESHIPS.get(woj_clean, [])
            if woj_clean in haystack or any(c in haystack for c in woj_cities):
                score += 10
                reasons.append(f"Obszar: {woj_clean}")

        if candidate.get("nip") or candidate.get("krs"):
            score += 8
            id_parts = []
            if candidate.get("nip"):
                id_parts.append(f"NIP {candidate['nip']}")
            if candidate.get("krs"):
                id_parts.append(f"KRS {candidate['krs']}")
            reasons.append("Wykryto " + ", ".join(id_parts))

        if any(marker in haystack for marker in DISSOLVED_MARKERS):
            score = min(score - 65, 25)
            warnings.append("Spółka wykreślona / w likwidacji lub zawieszona")

        return max(0, min(100, score)), reasons, warnings

    def _run_query(
        self,
        query: str,
        settings: AppSettings,
        client: httpx.Client,
    ) -> tuple[list[dict[str, str]], str, list[str]]:
        limit = settings.search.results_per_query
        warnings: list[str] = []

        if settings.search.serper_api_key:
            try:
                rows = search_serper(query, settings.search.serper_api_key, client, limit=limit)
                return rows, "serper_google", warnings
            except Exception as exc:
                warnings.append(f"Serper API błąd ({exc}) – próba bezpłatnej wyszukiwarki.")

        if settings.search.brave_api_key:
            try:
                rows = search_brave(query, settings.search.brave_api_key, client, limit=limit)
                return rows, "brave_search", warnings
            except Exception as exc:
                warnings.append(f"Brave Search błąd ({exc}) – próba bezpłatnej wyszukiwarki.")

        if self.ddgs_fn is not None or self.http_client is None:
            fn = self.ddgs_fn or search_ddgs
            try:
                rows = fn(query, limit=limit, region="pl-pl")
                if rows:
                    return rows, "ddgs", warnings
            except Exception as exc:
                warnings.append(f"Silnik DDGS niedostępny ({exc}) – próba DuckDuckGo HTML.")

        try:
            rows = search_duckduckgo_html(query, client, limit=limit)
            if rows:
                return rows, "duckduckgo_html", warnings
        except Exception as exc:
            warnings.append(f"DuckDuckGo HTML niedostępny ({exc}) – próba DuckDuckGo Lite.")

        try:
            rows = search_duckduckgo_lite(query, client, limit=limit)
            if rows:
                return rows, "duckduckgo_lite", warnings
            return [], "unavailable", warnings
        except Exception as exc:
            warnings.append(f"Wyszukiwarka DuckDuckGo Lite niedostępna ({exc}).")
            return [], "unavailable", warnings

    def search(
        self, brief: ProspectionBrief, settings: AppSettings | None = None
    ) -> dict[str, Any]:
        cfg = settings or AppSettings()
        plan = self.harness.plan_search(
            brief, cfg.ai, max_queries=cfg.search.max_queries
        )

        client, owns_client = self._make_client(timeout=12.0)
        warnings = list(plan.warnings)
        raw_hits: list[dict[str, Any]] = []
        providers_used: list[str] = []
        queries_executed: list[dict[str, Any]] = []
        uses_paid_api = bool(cfg.search.serper_api_key or cfg.search.brave_api_key)

        try:
            for idx, planned in enumerate(plan.queries):
                if (
                    idx > 0
                    and self.http_client is None
                    and self.ddgs_fn is None
                    and not uses_paid_api
                ):
                    time.sleep(random.uniform(0.7, 1.4))
                rows, prov, q_warn = self._run_query(planned.query, cfg, client)
                warnings.extend(q_warn)
                if prov != "unavailable" and prov not in providers_used:
                    providers_used.append(prov)
                queries_executed.append(
                    {
                        "query": planned.query,
                        "source_bucket": planned.source_bucket,
                        "label": planned.label,
                        "raw_count": len(rows),
                    }
                )
                for row in rows:
                    raw_hits.append(
                        {
                            **row,
                            "source_bucket": planned.source_bucket,
                            "source_label": planned.label,
                        }
                    )
        finally:
            if owns_client:
                client.close()

        existing_idx = self._load_existing_index()
        deduped: dict[str, dict[str, Any]] = {}
        alias_to_cid: dict[str, str] = {}

        for hit in raw_hits:
            raw_url = hit["url"]
            if _is_noise_result(raw_url):
                continue
            url = _canonicalize_krs_url(raw_url)
            domain = _registered_domain(url)
            title = hit["title"]
            snippet = hit["snippet"]
            combined_text = f"{title}\n{snippet}\n{url}"

            nips = _extract_valid_nips(combined_text)
            krs_list = _extract_krs_numbers(combined_text, url=url)
            regon = _extract_regon(combined_text)
            emails = _extract_emails(combined_text)
            phones = _extract_phones(combined_text)

            nip = nips[0] if nips else ""
            krs = krs_list[0] if krs_list else ""
            result_type = _classify_result_type(url)

            city_guess = ""
            postal_m = POSTAL_CITY_RE.search(combined_text)
            if postal_m:
                city_guess = postal_m.group(1).strip()
            elif brief.city and brief.city.strip().lower() in combined_text.lower():
                city_guess = brief.city.strip()

            hit_keys: list[str] = []
            if krs:
                hit_keys.append(f"krs:{krs}")
            if nip:
                hit_keys.append(f"nip:{nip}")
            if result_type == "contractor_site" and domain:
                hit_keys.append(f"domain:{domain}")
            if not hit_keys:
                hit_keys.append(f"url:{url.split('#', 1)[0].rstrip('/').lower()}")

            existing_cid = next((alias_to_cid[k] for k in hit_keys if k in alias_to_cid), None)
            if existing_cid is not None:
                prev = deduped[existing_cid]
                # Prefer direct contractor site over KRS/directory profile across queries
                if result_type == "contractor_site" and prev["result_type"] != "contractor_site":
                    prev["url"] = url
                    prev["domain"] = domain
                    prev["website"] = url
                    prev["result_type"] = result_type
                    prev["title"] = title
                if len(snippet) > len(prev["snippet"]):
                    prev["snippet"] = snippet
                if not prev["nip"] and nip:
                    prev["nip"] = nip
                if not prev["krs"] and krs:
                    prev["krs"] = krs
                if not prev["regon"] and regon:
                    prev["regon"] = regon
                if not prev["email"] and emails:
                    prev["email"] = emails[0]
                if not prev["phone"] and phones:
                    prev["phone"] = phones[0]
                if not prev["city"] and city_guess:
                    prev["city"] = city_guess
                if hit["source_label"] not in prev["found_via"]:
                    prev["found_via"].append(hit["source_label"])
                if not prev["already_in_db"]:
                    merged_match = (
                        existing_idx["nip"].get(prev["nip"])
                        or existing_idx["krs"].get(prev["krs"])
                        or (
                            existing_idx["domain"].get(prev["domain"])
                            if prev["result_type"] == "contractor_site"
                            else None
                        )
                    )
                    if merged_match is not None:
                        prev["already_in_db"] = True
                        prev["existing_contractor_id"] = merged_match
                for k in hit_keys:
                    alias_to_cid[k] = existing_cid
                continue

            company_name = _clean_company_title(title) or domain
            cid_match = (
                existing_idx["nip"].get(nip)
                or existing_idx["krs"].get(krs)
                or (
                    existing_idx["domain"].get(domain)
                    if result_type == "contractor_site"
                    else None
                )
                or existing_idx["name"].get(re.sub(r"\s+", " ", company_name.lower()))
            )

            cand_id = hashlib.sha1(hit_keys[0].encode("utf-8")).hexdigest()[:12]
            candidate: dict[str, Any] = {
                "candidate_id": cand_id,
                "company_name": company_name,
                "title": title,
                "url": url,
                "domain": domain,
                "website": url if result_type == "contractor_site" else "",
                "snippet": snippet,
                "result_type": result_type,
                "nip": nip,
                "krs": krs,
                "regon": regon,
                "email": emails[0] if emails else "",
                "phone": phones[0] if phones else "",
                "city": city_guess,
                "voivodeship": (brief.voivodeship or "").strip().lower(),
                "scope_hint": (brief.scope or "").strip(),
                "found_via": [hit["source_label"]],
                "already_in_db": cid_match is not None,
                "existing_contractor_id": cid_match,
                "enriched": False,
                "vat_status": "",
                "krs_status": "",
                "address": "",
                "legal_form": "",
                "representation_rule": "",
                "representatives": [],
                "pkd_codes": [],
            }
            deduped[cand_id] = candidate
            for k in hit_keys:
                alias_to_cid[k] = cand_id

        candidates = list(deduped.values())
        for candidate in candidates:
            score, reasons, cand_warnings = self._score_candidate(
                candidate, brief, plan.match_keywords
            )
            candidate["score"] = score
            candidate["reasons"] = reasons
            candidate["warnings"] = cand_warnings
        candidates.sort(key=lambda c: (-c["score"], c["company_name"].lower()))

        candidates, ai_warnings = self.harness.qualify_candidates_with_ai(
            brief, candidates, cfg.ai
        )
        warnings.extend(ai_warnings)

        trade_info = resolve_trade_info(brief.trade_code, brief.trade_name)
        anon_queries = self.contractor_svc.generate_anonymous_search_queries(
            trade_name=trade_info["name"],
            scope=brief.scope,
            voivodeship=brief.voivodeship,
            city=brief.city,
        )

        return {
            "engine_mode": plan.engine_mode,
            "search_provider": ", ".join(providers_used) if providers_used else "brak",
            "strategy_notes": plan.strategy_notes,
            "queries_executed": queries_executed,
            "warnings": list(dict.fromkeys(warnings)),
            "candidates": candidates,
            "portal_links": build_external_portal_links(brief),
            "llm_prompt": anon_queries["llm_prompt"],
        }

    def enrich_candidate(
        self,
        url: str = "",
        nip: str = "",
        krs: str = "",
        verify_registry: bool = True,
    ) -> dict[str, Any]:
        warnings: list[str] = []
        pages_checked: list[str] = []

        extracted_names: list[str] = []
        all_emails: list[str] = []
        all_phones: list[str] = []
        found_nips: list[str] = []
        found_krs: list[str] = []
        found_regon = ""
        found_city = ""
        found_address = ""
        website_url = ""

        if nip.strip():
            try:
                found_nips.append(normalize_and_validate_nip(nip))
            except InvalidIdentifierError as exc:
                warnings.append(str(exc))

        if krs.strip():
            try:
                found_krs.append(normalize_and_validate_krs(krs))
            except InvalidIdentifierError as exc:
                warnings.append(str(exc))

        clean_url = (url or "").strip()
        if clean_url:
            validated_url = _validate_public_http_url(
                clean_url, resolve_dns=(self.http_client is None)
            )
            result_type = _classify_result_type(validated_url)
            if result_type == "contractor_site":
                parsed_root = urlparse(validated_url)
                website_url = f"{parsed_root.scheme}://{parsed_root.netloc}/"

            client, owns_client = self._make_client(timeout=8.0)
            try:
                def _fetch_parse(target_url: str) -> tuple[lhtml.HtmlElement | None, str]:
                    resp = client.get(target_url)
                    if resp.status_code >= 400:
                        warnings.append(f"Strona {target_url} zwróciła HTTP {resp.status_code}.")
                        return None, ""
                    raw_text = resp.text[:MAX_HTML_BYTES]
                    low = raw_text.lower()
                    if any(marker in low for marker in ANTI_BOT_MARKERS):
                        warnings.append(
                            f"Strona {target_url} chroniona jest bramką anty-bot/CAPTCHA "
                            "– użyj bezpośredniego linku w przeglądarce."
                        )
                        return None, ""
                    pages_checked.append(str(resp.url))
                    doc = lhtml.fromstring(raw_text)
                    drop_xpath = "//script[not(@type='application/ld+json')] | //style | //noscript"
                    for bad in doc.xpath(drop_xpath):
                        bad.drop_tree()
                    text = " ".join(doc.text_content().split())
                    return doc, text

                main_doc, main_text = _fetch_parse(validated_url)
                sub_urls: list[str] = []
                if main_doc is not None:
                    docs_and_texts = [(main_doc, main_text)]
                    contact_sub, legal_sub = _pick_subpage_links(main_doc, validated_url)
                    if contact_sub:
                        sub_urls.append(contact_sub)
                    if legal_sub:
                        sub_urls.append(legal_sub)

                    for sub in sub_urls[:2]:
                        try:
                            _validate_public_http_url(sub, resolve_dns=(self.http_client is None))
                            sub_doc, sub_text = _fetch_parse(sub)
                            if sub_doc is not None:
                                docs_and_texts.append((sub_doc, sub_text))
                        except Exception:
                            continue

                    for doc, text in docs_and_texts:
                        jld = _extract_jsonld_info(doc)
                        if jld["name"]:
                            extracted_names.append(jld["name"])
                        if jld["email"]:
                            all_emails.append(jld["email"])
                        if jld["phone"]:
                            all_phones.append(jld["phone"])
                        if jld["city"] and not found_city:
                            found_city = jld["city"]
                        if jld["address"] and not found_address:
                            found_address = jld["address"]

                        all_emails.extend(_extract_emails(text, doc))
                        all_phones.extend(_extract_phones(text, doc))
                        for n in _extract_valid_nips(text):
                            if n not in found_nips:
                                found_nips.append(n)
                        for k in _extract_krs_numbers(text, url=validated_url):
                            if k not in found_krs:
                                found_krs.append(k)
                        if not found_regon:
                            found_regon = _extract_regon(text)
                        if not found_city:
                            pm = POSTAL_CITY_RE.search(text)
                            if pm:
                                found_city = pm.group(1).strip()

                    if not extracted_names:
                        titles = main_doc.xpath("//title/text()")
                        if titles:
                            cleaned_t = _clean_company_title(titles[0])
                            if cleaned_t:
                                extracted_names.append(cleaned_t)
            except ValueError:
                raise
            except Exception as exc:
                warnings.append(f"Nie udało się pobrać strony ({exc}).")
            finally:
                if owns_client:
                    client.close()

        ranked_emails = _rank_emails(all_emails)
        ranked_phones = _extract_phones(" ".join(all_phones))
        if not ranked_phones and all_phones:
            ranked_phones = [all_phones[0]]

        primary_nip = found_nips[0] if found_nips else ""
        primary_krs = found_krs[0] if found_krs else ""

        reg_profile_dict: dict[str, Any] | None = None
        if verify_registry and (primary_nip or primary_krs):
            try:
                profile = self.registry_client.verify_company(
                    nip=primary_nip or None,
                    krs=primary_krs or None,
                )
                reg_profile_dict = profile.model_dump(mode="json")
                if profile.nip and not primary_nip:
                    primary_nip = profile.nip
                if profile.krs and not primary_krs:
                    primary_krs = profile.krs
                if profile.regon:
                    found_regon = profile.regon
                if profile.city:
                    found_city = profile.city
                if profile.address:
                    found_address = profile.address
            except (
                RegistryUnavailableError,
                RegistryRateLimitError,
                InvalidIdentifierError,
            ) as exc:
                warnings.append(f"Weryfikacja KRS/VAT niepełna: {exc}")

        return {
            "company_name": (
                (reg_profile_dict or {}).get("name")
                or (extracted_names[0] if extracted_names else "")
            ),
            "nip": primary_nip,
            "krs": primary_krs,
            "regon": found_regon,
            "email": ranked_emails[0] if ranked_emails else "",
            "emails": ranked_emails[:5],
            "phone": ranked_phones[0] if ranked_phones else "",
            "phones": ranked_phones[:5],
            "city": found_city,
            "voivodeship": (reg_profile_dict or {}).get("voivodeship", ""),
            "address": found_address,
            "legal_form": (reg_profile_dict or {}).get("legal_form", ""),
            "website": website_url,
            "vat_status": (reg_profile_dict or {}).get("vat_status", ""),
            "krs_status": (reg_profile_dict or {}).get("krs_status", ""),
            "representation_rule": (reg_profile_dict or {}).get("representation_rule", ""),
            "representatives": (
                (reg_profile_dict or {}).get("vat_representatives")
                or (reg_profile_dict or {}).get("krs_board_roles")
                or []
            ),
            "pkd_codes": (reg_profile_dict or {}).get("pkd_codes") or [],
            "registry_profile": reg_profile_dict,
            "pages_checked": pages_checked,
            "warnings": list(dict.fromkeys(warnings)),
        }

    def import_candidate(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("Nazwa firmy jest wymagana do zapisu w bazie.")

        nip = ""
        krs = ""
        if payload.get("nip"):
            try:
                nip = normalize_and_validate_nip(str(payload["nip"]))
            except InvalidIdentifierError:
                nip = ""
        if payload.get("krs"):
            try:
                krs = normalize_and_validate_krs(str(payload["krs"]))
            except InvalidIdentifierError:
                krs = ""

        website = str(payload.get("website") or "").strip()
        domain = _registered_domain(website) if website else ""
        idx = self._load_existing_index()
        existing_id = (
            idx["nip"].get(nip)
            or idx["krs"].get(krs)
            or (idx["domain"].get(domain) if domain else None)
            or idx["name"].get(re.sub(r"\s+", " ", name.lower()))
        )

        trade_code = str(payload.get("trade_code") or "").strip().upper()
        scope_tags = str(payload.get("scope_tags") or "").strip()
        trades = [{"trade_code": trade_code, "scope_tags": scope_tags}] if trade_code else None

        email = str(payload.get("email") or "").strip()
        phone = str(payload.get("phone") or "").strip()
        contacts = (
            [{"full_name": "Dział Ofertowania", "email": email, "phone": phone, "is_primary": True}]
            if (email or phone)
            else None
        )

        status = str(payload.get("status") or "active").strip().lower()
        if status not in {"active", "quarantine", "blacklisted"}:
            status = "active"

        record_data: dict[str, Any] = {
            "name": name,
            "nip": nip,
            "krs": krs,
            "regon": str(payload.get("regon") or "").strip(),
            "legal_form": str(payload.get("legal_form") or "").strip(),
            "voivodeship": str(payload.get("voivodeship") or "").strip().lower(),
            "city": str(payload.get("city") or "").strip(),
            "address": str(payload.get("address") or "").strip(),
            "website": website,
            "pkd_codes": payload.get("pkd_codes") or [],
            "representation_rule": str(payload.get("representation_rule") or "").strip(),
            "representatives": payload.get("representatives") or [],
            "vat_status": str(payload.get("vat_status") or "").strip(),
            "krs_status": str(payload.get("krs_status") or "").strip(),
            "status": status,
            "notes": str(payload.get("notes") or "").strip(),
        }
        if trades is not None:
            record_data["trades"] = trades
        if contacts is not None:
            record_data["contacts"] = contacts

        if existing_id is not None:
            existing = self.contractor_svc.get_contractor(existing_id)
            if not record_data.get("notes") and existing.get("notes"):
                record_data["notes"] = existing["notes"]
            if trades is not None:
                merged_trades = list(existing.get("trades") or [])
                if not any(t.get("trade_code") == trade_code for t in merged_trades):
                    merged_trades.extend(trades)
                record_data["trades"] = merged_trades
            if contacts is not None and existing.get("contacts"):
                existing_emails = {
                    str(c.get("email") or "").lower() for c in existing["contacts"]
                }
                if email and email.lower() in existing_emails:
                    record_data["contacts"] = existing["contacts"]
                else:
                    record_data["contacts"] = existing["contacts"] + contacts
            saved = self.contractor_svc.update_contractor(existing_id, record_data)
            return {"contractor": saved, "created": False}

        saved = self.contractor_svc.create_contractor(record_data)
        return {"contractor": saved, "created": True}
