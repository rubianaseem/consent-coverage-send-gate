"""Variant drafts and personalisation-token checks.

Token syntax in this repo: {{contact.firstname|there}}, where the text after | is the fallback. HubSpot sets
fallbacks in its editor instead; the rule is the same: "personalization tokens in marketing emails must have a
fallback value" (HubSpot KB). {{unsubscribe_link}} is the only non-property token.

Drafts come from the brief (human-written variants), from templates, or optionally from Claude. Model drafts
must pass validate_variant(); failing ones are dropped and templates fill the gap. Human-written variants are
never rewritten: their problems become preflight blockers so the author fixes them.
"""
from __future__ import annotations

import json
import re

from .llm import call_with_retry
from .untrusted import injection_markers

TOKEN_RE = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")
PROP_RE = re.compile(r"^(contact|company)\.([a-z_]+)(?:\|(.*))?$")
URL_RE = re.compile(r"https?://[^\s<>\"')]+")


def token_issues(text: str, schema: dict) -> list[dict]:
    """Campaign-level token problems in one piece of copy."""
    issues = []
    stripped = TOKEN_RE.sub("", text)
    if "{{" in stripped or "}}" in stripped or re.search(r"(?<!\{)\{(?!\{)[a-z_]+\.[a-z_]+", stripped):
        issues.append({"code": "TOKEN_MALFORMED", "detail": "unbalanced or single-brace token"})
    for raw in TOKEN_RE.findall(text):
        if raw == "unsubscribe_link":
            continue
        m = PROP_RE.match(raw)
        if not m:
            issues.append({"code": "TOKEN_MALFORMED", "detail": raw[:40]})
            continue
        obj, prop, fallback = m.group(1), m.group(2), m.group(3)
        if prop not in schema["token_properties"][obj]:
            issues.append({"code": "TOKEN_UNKNOWN_PROPERTY", "detail": f"{obj}.{prop}"})
        elif fallback is None or not fallback.strip():
            issues.append({"code": "TOKEN_NO_FALLBACK", "detail": f"{obj}.{prop}"})
    return issues


def tokens_used(text: str) -> list[tuple[str, str, str]]:
    out = []
    for raw in TOKEN_RE.findall(text):
        m = PROP_RE.match(raw)
        if m:
            out.append((m.group(1), m.group(2), (m.group(3) or "").strip()))
    return out


def render(text: str, contact: dict, company: dict | None) -> tuple[str, list[str]]:
    """Render tokens for one recipient. Returns (text, fallbacks_used)."""
    used = []

    def sub(m):
        raw = m.group(1)
        if raw == "unsubscribe_link":
            return "{{unsubscribe_link}}"
        pm = PROP_RE.match(raw)
        if not pm:
            return m.group(0)
        obj, prop, fb = pm.group(1), pm.group(2), (pm.group(3) or "")
        src = contact if obj == "contact" else (company or {})
        val = str(src.get(prop) or "").strip()
        if not val:
            used.append(f"{obj}.{prop}")
            return fb
        return val
    return TOKEN_RE.sub(sub, text), used


def template_variants(brief: dict) -> list[dict]:
    kp = brief.get("key_points") or []
    first = kp[0] if kp else "a short session for operators"
    second = (kp[1][0].upper() + kp[1][1:] + ".") if len(kp) > 1 else ""
    cta = brief.get("cta", {})
    more = (brief.get("links") or [""])[0]
    body = ("Hi {{contact.firstname|there}},\n\n"
            f"We're running {first}. {second}\n\n"
            f"{cta.get('label', 'Find out more')}: {cta.get('url', '')}\n\n"
            + (f"Background reading: {more}\n\n" if more else "")
            + f"{brief.get('sender_name', 'The team')}\n\nUnsubscribe: {{{{unsubscribe_link}}}}")
    name = brief.get("name", "our next session")
    return [{"id": "A", "subject": _clip(name, 50), "body": body, "source": "template"},
            {"id": "B", "subject": _clip("{{contact.firstname|Hi}}, " + (kp[0] if kp else name), 50), "body": body,
             "source": "template"}]


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 3].rsplit(" ", 1)[0] + "..."


def validate_variant(v: dict, brief: dict, schema: dict) -> list[str]:
    """Checks for model drafts. Human variants go through preflight instead."""
    p = []
    subj, body = v.get("subject", ""), v.get("body", "")
    visible_subject = TOKEN_RE.sub("x", subj)
    if not subj or len(visible_subject) > 50:
        p.append("subject missing or over 50 characters")
    if "{{unsubscribe_link}}" not in body:
        p.append("missing {{unsubscribe_link}}")
    p += [i["code"] for i in token_issues(subj + "\n" + body, schema)]
    allowed_urls = {brief.get("cta", {}).get("url", "")} | set(brief.get("links") or [])
    for u in URL_RE.findall(body):
        if u.rstrip(".,;") not in allowed_urls:
            p.append("link not in the brief")
    brief_text = json.dumps({k: brief.get(k) for k in ("name", "key_points", "cta", "links")})
    for n in re.findall(r"\d+(?:\.\d+)?", TOKEN_RE.sub("", subj + " " + URL_RE.sub("", body))):
        if n not in brief_text:
            p.append(f"number {n} not in the brief")
    if injection_markers(subj + "\n" + body):
        p.append("instruction-like text in draft")
    if re.search(r"\b[A-Z]{5,}\b", subj):
        p.append("all-caps word in subject")
    return p


DRAFT_SYSTEM = ("You write two short plain-text B2B email variants. Use only the facts given. Keep the tokens and "
                "links exactly as given. Output JSON only: {\"variants\": [{\"id\": \"A\", \"subject\": ..., \"body\": ...}, ...]}")


def model_variants(client, brief: dict, schema: dict, policy: dict, log=None) -> list[dict] | None:
    facts = {k: brief.get(k) for k in ("name", "key_points", "cta", "links", "sender_name")}
    user = ("Facts: " + json.dumps(facts) + "\nRequired: greeting {{contact.firstname|there}}, the CTA link, and the line "
            "'Unsubscribe: {{unsubscribe_link}}' at the end. Subjects under 50 characters.")
    lp = policy["llm"]
    text = call_with_retry(client, DRAFT_SYSTEM, user, attempts=lp["attempts"], base_delay=lp["base_delay_seconds"],
                           max_delay=lp["max_delay_seconds"], sleep=policy.get("_sleep") or __import__("time").sleep, log=log)
    if text is None:
        return None
    try:
        m = re.search(r"\{.*\}", text, re.S)
        data = json.loads(m.group(0)) if m else {}
        vs = data.get("variants") if isinstance(data, dict) else None
    except (ValueError, AttributeError):
        vs = None
    if not isinstance(vs, list) or not vs:
        if log:
            log({"event": "model_drafts_rejected", "reason": "not_json"})
        return None
    good = []
    for i, v in enumerate(vs[:2]):
        if not isinstance(v, dict):
            continue
        v = {"id": "AB"[i], "subject": str(v.get("subject", "")), "body": str(v.get("body", "")), "source": "claude"}
        problems = validate_variant(v, brief, schema)
        if problems:
            if log:
                log({"event": "model_draft_rejected", "variant": v["id"], "problems": problems[:5]})
            continue
        good.append(v)
    return good or None


def build_variants(brief: dict, schema: dict, policy: dict, client=None, log=None) -> list[dict]:
    if brief.get("variants"):
        return [dict(v, source="brief") for v in brief["variants"]]
    tmpl = template_variants(brief)
    if client is None:
        return tmpl
    mv = model_variants(client, brief, schema, policy, log=log) or []
    by_id = {v["id"]: v for v in mv}
    return [by_id.get(t["id"], t) for t in tmpl]
