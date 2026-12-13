"""Results summary with a numeric faithfulness check.

The summary (template, or optional Claude) may only state numbers that appear in the SQL results, and a number
written right before a metric word must equal that metric (scoped to "Variant A/B" when the sentence names one).
A model summary that fails either check is dropped and the template summary is used; the trace records why.
Limit, stated in docs/EVALUATION.md: the binding check only covers the metric words in METRIC_WORDS. A number
with a correct value but a misleading verb elsewhere in the sentence is not detected.
"""
from __future__ import annotations

import json
import re

from .llm import call_with_retry
from .untrusted import injection_markers

METRIC_WORDS = {
    "sent": "sent", "recipients": "sent", "delivered": "delivered", "bounced": "bounced", "bounce": "bounced",
    "clicked": "human_clickers", "clickers": "human_clickers", "people clicked": "human_clickers",
    "registered": "registrations", "registrations": "registrations", "registration": "registrations",
    "machine": "machine_clicks_excluded",
}
METRIC_PHRASES = [("registrations outside", "registrations_outside_window"), ("machine clicks", "machine_clicks_excluded")]
NUM_RE = re.compile(r"(?<![\w.-])(\d+(?:\.\d+)?)(%?)(?![\w-])")


def _fmt(v) -> str:
    return str(int(v)) if float(v).is_integer() else str(v)


def allowed_numbers(results: dict) -> set[str]:
    vals = {_fmt(results["window_days"])}
    for d in [results["totals"], *results["by_variant"].values()]:
        vals |= {_fmt(v) for v in d.values() if isinstance(v, (int, float))}
    return vals


def _strip_ids(text: str, results: dict, campaign_id: str) -> str:
    t = text.replace(campaign_id, " ").replace(results.get("event_id", ""), " ")
    return re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", t)


def check_faithfulness(text: str, results: dict, campaign_id: str) -> list[str]:
    problems = []
    allowed = allowed_numbers(results)
    t = _strip_ids(text, results, campaign_id)
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", t):
        scope = results["totals"]
        m = re.search(r"\bvariant ([A-Z])\b", sentence, re.I)
        if m and m.group(1).upper() in results["by_variant"]:
            scope = results["by_variant"][m.group(1).upper()]
        for nm in NUM_RE.finditer(sentence):
            n, pct = nm.group(1), nm.group(2)
            if _fmt(float(n)) not in allowed:
                problems.append(f"number {n} is not in the SQL results")
                continue
            after = sentence[nm.end(): nm.end() + 40].lower()
            words = re.findall(r"[a-z]+", after)[:4]
            joined = " ".join(words)
            phrase = next((k for ph, k in METRIC_PHRASES if joined.startswith(ph)), None)
            if phrase and not pct:
                if _fmt(results["totals"][phrase]) != _fmt(float(n)):
                    problems.append(f"'{n} {joined}' does not match {phrase}={results['totals'][phrase]}")
                continue
            for w in words:
                key = METRIC_WORDS.get(w)
                if key and not pct and key in scope:
                    if _fmt(scope[key]) != _fmt(float(n)):
                        problems.append(f"'{n} {w}' does not match {key}={scope[key]}")
                    break
            if pct:
                rate_keys = [k for k in ("human_click_rate_pct", "registration_rate_pct") if k in scope]
                if not any(_fmt(scope[k]) == _fmt(float(n)) for k in rate_keys):
                    problems.append(f"rate {n}% does not match a rate in scope")
    return problems


def template_summary(results: dict, campaign_id: str) -> str:
    t = results["totals"]
    lines = [f"Campaign {campaign_id}: {t['sent']} recipients sent, {t['delivered']} delivered and {t['bounced']} bounced.",
             f"{t['human_clickers']} people clicked with human-likely clicks ({t['human_click_rate_pct']}% of delivered); "
             f"{t['machine_clicks_excluded']} machine clicks were excluded.",
             f"{t['registrations']} registered for {results['event_id']} within {results['window_days']} days of their send "
             f"({t['registration_rate_pct']}% of delivered)."]
    for v, d in sorted(results["by_variant"].items()):
        lines.append(f"Variant {v}: {d['sent']} sent, {d['human_clickers']} clicked, {d['registrations']} registered.")
    lines.append(f"Not credited: {t['registrations_outside_window']} registrations outside the window and "
                 f"{t['registrations_not_sent']} from people who were not sent this email.")
    return "\n".join(lines)


SYSTEM = ("Write a 3-5 sentence plain summary of campaign results for a marketing ops lead. Use only numbers from the "
          "JSON. Do not compute new numbers. Do not speculate about causes.")


def build_summary(results: dict, campaign_id: str, policy: dict, client=None, log=None) -> dict:
    tmpl = template_summary(results, campaign_id)
    tp = check_faithfulness(tmpl, results, campaign_id)
    if tp:  # a template failing its own check is a bug; surface it loudly
        raise AssertionError(f"template summary failed faithfulness: {tp}")
    if client is None:
        return {"text": tmpl, "source": "template", "problems": []}
    payload = {k: results[k] for k in ("totals", "by_variant", "window_days", "event_id")}
    lp = policy["llm"]
    text = call_with_retry(client, SYSTEM, json.dumps(payload), attempts=lp["attempts"], base_delay=lp["base_delay_seconds"],
                           max_delay=lp["max_delay_seconds"], sleep=policy.get("_sleep") or __import__("time").sleep, log=log)
    if not text:
        return {"text": tmpl, "source": "template", "problems": ["model unavailable"]}
    problems = check_faithfulness(text, results, campaign_id)
    if injection_markers(text):
        problems.append("instruction-like text in summary")
    if problems:
        if log:
            log({"event": "model_summary_rejected", "problems": problems[:5]})
        return {"text": tmpl, "source": "template", "problems": problems}
    return {"text": text.strip(), "source": "claude", "problems": []}
