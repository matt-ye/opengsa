"""Submit public sitemap URLs to Bing Webmaster JSON API after site deployment."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable, Iterable, Mapping

DEFAULT_SITE_URL = "https://opengsa.mattye.dev"
BING_API_BASE = "https://ssl.bing.com/webmaster/api.svc/json"
MAX_BATCH_SIZE = 500
MAX_URLS_CAP = 5000
HTTP_TIMEOUT = 25
SECRET_ENV_NAMES = ("BING_WEBMASTER_API_KEY", "OPENGSA_BING_WEBMASTER_API_KEY")
SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
USER_AGENT = "OpenGSA-BingSubmit/1.0 (+https://opengsa.mattye.dev)"

TransportFn = Callable[[str, str, dict | None, int], tuple[int, str]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Block HTTP redirects so API keys in query strings are never forwarded."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _redact_secret(text: str, secret: str = "") -> str:
    """Redact API key strings and apikey query parameters from error output."""
    cleaned = str(text or "")
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
        quoted = urllib.parse.quote(secret, safe="")
        if quoted:
            cleaned = cleaned.replace(quoted, "[REDACTED]")
    cleaned = re.sub(r"(?i)(apikey=)[^&\s\"']+", r"\1[REDACTED]", cleaned)
    return cleaned


def resolve_api_key(env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Return (api_key, env_name) from environment or ('', '') when unset."""
    source = os.environ if env is None else env
    for name in SECRET_ENV_NAMES:
        value = str(source.get(name, "") or "").strip()
        if value:
            return value, name
    return "", ""


def _url_priority(url: str) -> tuple[int, int]:
    """Prioritize homepage, then topic/deadline hubs, then remaining pages."""
    path = urllib.parse.urlsplit(url).path or "/"
    if path == "/":
        return (0, 0)
    if path.startswith("/topics/") or path.startswith("/deadlines/"):
        return (1, 0)
    return (2, 0)


def extract_sitemap_urls(sitemap_path: Path, site_url: str = DEFAULT_SITE_URL) -> list[str]:
    """Parse sitemap.xml, keep same-host https URLs, deduplicate, and prioritize."""
    if not sitemap_path.is_file():
        raise FileNotFoundError(f"Sitemap file not found: {sitemap_path}")

    target_host = urllib.parse.urlsplit(site_url).netloc.lower()
    if not target_host:
        raise ValueError(f"Invalid site_url: {site_url}")

    tree = ET.parse(sitemap_path)
    root = tree.getroot()
    locs: Iterable[ET.Element] = root.findall(f".//{SITEMAP_NS}loc")
    urls: list[str] = []
    seen: set[str] = set()

    for elem in list(locs) or root.findall(".//loc"):
        raw = (elem.text or "").strip()
        if not raw:
            continue
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme.lower() != "https" or parsed.netloc.lower() != target_host:
            continue
        if raw not in seen:
            seen.add(raw)
            urls.append(raw)

    indexed = list(enumerate(urls))
    indexed.sort(key=lambda item: (_url_priority(item[1])[0], item[0]))
    return [url for _, url in indexed]


def default_transport(
    method: str,
    url: str,
    payload: dict | None = None,
    timeout: int = HTTP_TIMEOUT,
) -> tuple[int, str]:
    """Perform a single non-redirecting JSON HTTP request."""
    data = None
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"

    request = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        try:
            body = err.read().decode("utf-8", errors="replace")
        finally:
            err.close()
        return err.code, body


def _parse_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def get_url_submission_quota(
    site_url: str,
    api_key: str,
    *,
    transport: TransportFn = default_transport,
) -> dict:
    """Query Bing Webmaster GetUrlSubmissionQuota for remaining daily/monthly quota."""
    query = urllib.parse.urlencode({"siteUrl": site_url, "apikey": api_key})
    endpoint = f"{BING_API_BASE}/GetUrlSubmissionQuota?{query}"
    try:
        status, body = transport("GET", endpoint, None, HTTP_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": 0, "error": _redact_secret(str(exc), api_key)}

    if not 200 <= status < 300:
        return {
            "ok": False,
            "status": status,
            "error": _redact_secret(body[:300], api_key),
        }

    try:
        parsed = json.loads(body or "{}")
    except json.JSONDecodeError as exc:
        return {"ok": False, "status": status, "error": _redact_secret(str(exc), api_key)}

    data = parsed.get("d") if isinstance(parsed, dict) and isinstance(parsed.get("d"), dict) else parsed
    if not isinstance(data, dict):
        return {"ok": False, "status": status, "error": "unexpected_quota_payload"}

    return {
        "ok": True,
        "status": status,
        "daily_quota": _parse_int(data.get("DailyQuota")),
        "monthly_quota": _parse_int(data.get("MonthlyQuota")),
    }


def submit_url_batch(
    site_url: str,
    urls: list[str],
    api_key: str,
    *,
    transport: TransportFn = default_transport,
) -> dict:
    """POST up to 500 URLs to Bing Webmaster SubmitUrlbatch."""
    query = urllib.parse.urlencode({"apikey": api_key})
    endpoint = f"{BING_API_BASE}/SubmitUrlbatch?{query}"
    payload = {"siteUrl": site_url, "urlList": list(urls)}
    try:
        status, body = transport("POST", endpoint, payload, HTTP_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "status": 0,
            "count": len(urls),
            "error": _redact_secret(str(exc), api_key),
        }

    if not 200 <= status < 300:
        return {
            "ok": False,
            "status": status,
            "count": len(urls),
            "error": _redact_secret(body[:300], api_key),
        }

    return {"ok": True, "status": status, "count": len(urls)}


def run_submission(
    sitemap_path: Path,
    *,
    site_url: str = DEFAULT_SITE_URL,
    max_urls: int = MAX_BATCH_SIZE,
    dry_run: bool = False,
    check_quota: bool = True,
    env: Mapping[str, str] | None = None,
    transport: TransportFn = default_transport,
) -> dict:
    """Select prioritized sitemap URLs, check Bing quota, and submit in <=500 batches."""
    normalized_site = site_url.rstrip("/")
    capped_max = max(1, min(int(max_urls), MAX_URLS_CAP))
    urls = extract_sitemap_urls(sitemap_path, site_url=normalized_site)
    selected = urls[:capped_max]

    if dry_run:
        return {
            "ok": True,
            "skipped": False,
            "dry_run": True,
            "site_url": normalized_site,
            "total_in_sitemap": len(urls),
            "selected_count": len(selected),
            "sample_urls": selected[:10],
            "submitted": 0,
            "batches": 0,
        }

    api_key, env_name = resolve_api_key(env)
    if not api_key:
        return {
            "ok": True,
            "skipped": True,
            "reason": "missing_bing_api_key",
            "site_url": normalized_site,
            "total_in_sitemap": len(urls),
            "submitted": 0,
            "batches": 0,
        }

    if not selected:
        return {
            "ok": True,
            "skipped": True,
            "reason": "no_matching_urls",
            "site_url": normalized_site,
            "total_in_sitemap": 0,
            "submitted": 0,
            "batches": 0,
        }

    quota_info = None
    allowed_count = len(selected)
    if check_quota:
        quota_info = get_url_submission_quota(normalized_site, api_key, transport=transport)
        if not quota_info.get("ok"):
            return {
                "ok": False,
                "skipped": False,
                "reason": "quota_check_failed",
                "site_url": normalized_site,
                "key_env": env_name,
                "quota": quota_info,
                "total_in_sitemap": len(urls),
                "submitted": 0,
                "batches": 0,
            }
        daily = quota_info.get("daily_quota")
        monthly = quota_info.get("monthly_quota")
        if (daily is not None and daily <= 0) or (monthly is not None and monthly <= 0):
            return {
                "ok": True,
                "skipped": True,
                "reason": "quota_exhausted",
                "site_url": normalized_site,
                "key_env": env_name,
                "quota": quota_info,
                "total_in_sitemap": len(urls),
                "submitted": 0,
                "batches": 0,
            }
        if daily is not None:
            allowed_count = min(allowed_count, daily)
        if monthly is not None:
            allowed_count = min(allowed_count, monthly)

    to_submit = selected[:allowed_count]
    results: list[dict] = []
    submitted = 0
    ok = True

    for start in range(0, len(to_submit), MAX_BATCH_SIZE):
        chunk = to_submit[start : start + MAX_BATCH_SIZE]
        batch_result = submit_url_batch(normalized_site, chunk, api_key, transport=transport)
        results.append(batch_result)
        if batch_result.get("ok"):
            submitted += len(chunk)
        else:
            ok = False
            break

    summary: dict = {
        "ok": ok,
        "skipped": False,
        "site_url": normalized_site,
        "key_env": env_name,
        "total_in_sitemap": len(urls),
        "submitted": submitted,
        "batches": len(results),
        "results": results,
    }
    if quota_info is not None:
        summary["quota"] = quota_info
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Submit sitemap URLs to Bing Webmaster API.")
    parser.add_argument(
        "--sitemap",
        type=Path,
        default=Path("dist/site/sitemap.xml"),
        help="Path to sitemap.xml (default: dist/site/sitemap.xml).",
    )
    parser.add_argument(
        "--site-url",
        default=DEFAULT_SITE_URL,
        help=f"Verified site root URL in Bing Webmaster (default: {DEFAULT_SITE_URL}).",
    )
    parser.add_argument(
        "--max-urls",
        type=int,
        default=MAX_BATCH_SIZE,
        help=f"Maximum URLs to submit per run (default: {MAX_BATCH_SIZE}, cap: {MAX_URLS_CAP}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and prioritize URLs without calling Bing Webmaster API.",
    )
    parser.add_argument(
        "--skip-quota-check",
        action="store_true",
        help="Skip GetUrlSubmissionQuota pre-check before SubmitUrlbatch.",
    )
    args = parser.parse_args(argv)

    summary = run_submission(
        args.sitemap,
        site_url=args.site_url,
        max_urls=args.max_urls,
        dry_run=args.dry_run,
        check_quota=not args.skip_quota_check,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
