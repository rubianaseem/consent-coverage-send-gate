"""Link and UTM checks. Rules follow my utm-governance-agent (lowercase values, required source/medium/campaign,
naming pattern), narrowed to one campaign: every link must carry this campaign's utm_campaign.

Google Analytics: "When you add parameters to a URL, you should always use utm_source, utm_medium, and
utm_campaign" and "Parameter values are case sensitive". Links are not fetched (offline); see docs/DETAILS.md.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlsplit

from .drafts import URL_RE


def extract_links(brief: dict, variants: list[dict]) -> list[str]:
    urls = []
    for v in variants:
        urls += [u.rstrip(".,;") for u in URL_RE.findall(v.get("body", ""))]
    if brief.get("cta", {}).get("url"):
        urls.append(brief["cta"]["url"])
    urls += list(brief.get("links") or [])
    seen, out = set(), []
    for u in urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def link_issues(url: str, campaign_id: str, policy: dict) -> list[dict]:
    rules = policy["utm"]
    out = []

    def add(code, detail=""):
        out.append({"code": code, "link": url, "detail": detail})
    if re.search(r"\s", url):
        add("LINK_MALFORMED", "whitespace in URL")
        return out
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https":
        add("LINK_NOT_HTTPS")
    if not host or "." not in host:
        add("LINK_MALFORMED", "no host")
        return out
    if any(host == b or host.startswith(b) for b in rules["blocked_hosts"]):
        add("LINK_BLOCKED_HOST", host)
    if not any(host == d or host.endswith("." + d) for d in rules["allowed_link_domains"]):
        add("LINK_DOMAIN_NOT_ALLOWED", host)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    keys = [k for k, _ in pairs]
    utm = {k: v for k, v in pairs if k.startswith("utm_")}
    for k in set(keys):
        if k.startswith("utm_") and keys.count(k) > 1:
            add("UTM_DUPLICATE_PARAM", k)
    missing = [k for k in rules["required"] if not utm.get(k)]
    if missing:
        add("UTM_MISSING", ",".join(missing))
    for k, v in utm.items():
        if v != v.lower() or k != k.lower():
            add("UTM_NOT_LOWERCASE", k)
    if utm.get("utm_medium") and utm["utm_medium"].lower() != rules["medium_for_email"]:
        add("UTM_MEDIUM_WRONG", utm["utm_medium"])
    if utm.get("utm_campaign") and utm["utm_campaign"].lower() != campaign_id:
        add("UTM_CAMPAIGN_MISMATCH", utm["utm_campaign"])
    return out
