"""Small shared helpers: time, hashing, canonical JSON, CSV decoding with encoding detection."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path


def parse_dt(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    s = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt: datetime | None) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else ""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_obj(obj) -> str:
    return sha256_bytes(canonical_json(obj).encode())


def write_json(path, obj) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def norm_key(text: str) -> str:
    """Normalise a header or label for comparison: NFKC, lowercase, alphanumerics only."""
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = t.replace("\u200b", "").replace("\ufeff", "")
    return re.sub(r"[^a-z0-9]+", "", t)


def tokens(text: str) -> list[str]:
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = re.sub(r"([a-z])([A-Z])", r"\1 \2", t)
    return [w for w in re.split(r"[^a-z0-9]+", t) if w]


def decode_bytes(data: bytes) -> tuple[str, str, list[str]]:
    """Decode an uploaded file. Returns (text, encoding, file_findings).

    UTF-8 (with or without BOM) is accepted. Anything else is decoded as cp1252 and flagged,
    because HubSpot asks for UTF-8 when a file has non-English characters.
    """
    findings = []
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
        findings.append("BOM_STRIPPED")
    try:
        return data.decode("utf-8"), "utf-8", findings
    except UnicodeDecodeError:
        findings.append("ENCODING_NOT_UTF8")
        return data.decode("cp1252", errors="replace"), "cp1252", findings


def parse_csv_text(text: str) -> tuple[list[str], list[list[str]]]:
    """Parse CSV text, skipping comment lines that start with '#'. Returns (headers, rows)."""
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    reader = csv.reader(io.StringIO("\n".join(lines)))
    allrows = [r for r in reader if any(c.strip() for c in r)]
    if not allrows:
        return [], []
    headers = [h.strip() for h in allrows[0]]
    rows = []
    for r in allrows[1:]:
        r = list(r) + [""] * (len(headers) - len(r))
        rows.append(r[: len(headers)])
    return headers, rows


def write_csv(path, rows: list[dict], fields: list[str]) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def mask_email(email: str) -> str:
    """Pseudonymise an email for plans and traces (a hash prefix; pseudonymisation, not anonymisation)."""
    return "rec_" + sha256_bytes((email or "").strip().lower().encode())[:10]
