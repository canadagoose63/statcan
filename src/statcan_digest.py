#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any


WDS_BASE = "https://www150.statcan.gc.ca/t1/wds/rest"
DEFAULT_CONFIG = "config.json"
DEFAULT_OUT_DIR = "outputs"


@dataclass
class Config:
    webhook_url: str | None
    timezone: str
    language: str
    category_rules: dict[str, list[str]]
    whatsapp_enabled: bool
    whatsapp_to: str | None
    whatsapp_from: str | None
    whatsapp_twilio_account_sid: str | None
    whatsapp_twilio_auth_token_env: str
    whatsapp_max_items: int


def http_get_json(url: str, timeout: int = 20) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "statcan-digest/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw)


def load_config(path: Path) -> Config:
    if not path.exists():
        raise FileNotFoundError(f"Missing config file: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    whatsapp = data.get("whatsapp", {})
    return Config(
        webhook_url=data.get("webhook_url"),
        timezone=data.get("timezone", "America/Toronto"),
        language=data.get("language", "en"),
        category_rules=data.get("category_rules", {}),
        whatsapp_enabled=bool(whatsapp.get("enabled", False)),
        whatsapp_to=whatsapp.get("to"),
        whatsapp_from=whatsapp.get("from"),
        whatsapp_twilio_account_sid=whatsapp.get("twilio_account_sid"),
        whatsapp_twilio_auth_token_env=whatsapp.get("twilio_auth_token_env", "TWILIO_AUTH_TOKEN"),
        whatsapp_max_items=int(whatsapp.get("max_items", 8)),
    )


def normalize_changed_cube_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        obj = payload.get("object", [])
    else:
        obj = payload

    if isinstance(obj, list) and obj and isinstance(obj[0], list):
        rows = obj[0]
    else:
        rows = obj if isinstance(obj, list) else []

    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = row.get("productId")
        if pid is None:
            continue
        out.append(row)
    return out


def fetch_changed_cubes(target_date: str) -> list[dict[str, Any]]:
    url = f"{WDS_BASE}/getChangedCubeList/{urllib.parse.quote(target_date)}"
    payload = http_get_json(url)
    return normalize_changed_cube_payload(payload)


def fetch_codesets() -> dict[str, Any]:
    return http_get_json(f"{WDS_BASE}/getCodeSets")


def fetch_all_cubes_lite() -> list[dict[str, Any]]:
    payload = http_get_json(f"{WDS_BASE}/getAllCubesListLite")
    if isinstance(payload, dict) and isinstance(payload.get("object"), list):
        return payload["object"]
    if isinstance(payload, list):
        return payload
    return []


def fetch_full_download_url(pid: int | str, language: str = "en") -> str | None:
    url = f"{WDS_BASE}/getFullTableDownloadCSV/{pid}/{language}"
    payload = http_get_json(url)
    if isinstance(payload, dict):
        obj = payload.get("object")
        if isinstance(obj, str) and obj.startswith("http"):
            return obj
    fallback = f"https://www150.statcan.gc.ca/n1/tbl/csv/{pid}-{ 'eng' if language == 'en' else 'fra'}.zip"
    return fallback


def load_or_refresh_cache(cache_dir: Path, force_refresh: bool = False) -> tuple[dict[str, str], dict[int, dict[str, Any]]]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    codes_cache = cache_dir / "codesets.json"
    cubes_cache = cache_dir / "all_cubes_lite.json"

    if force_refresh or (not codes_cache.exists()):
        codes_raw = fetch_codesets()
        codes_cache.write_text(json.dumps(codes_raw, ensure_ascii=False), encoding="utf-8")
    else:
        codes_raw = json.loads(codes_cache.read_text(encoding="utf-8"))

    if force_refresh or (not cubes_cache.exists()):
        cubes_raw = fetch_all_cubes_lite()
        cubes_cache.write_text(json.dumps(cubes_raw, ensure_ascii=False), encoding="utf-8")
    else:
        cubes_raw = json.loads(cubes_cache.read_text(encoding="utf-8"))

    code_obj = codes_raw.get("object", codes_raw)
    subject_map: dict[str, str] = {}
    for row in code_obj.get("subject", []):
        code = str(row.get("subjectCode", "")).strip()
        desc = row.get("subjectDescEn", "").strip()
        if code and desc:
            subject_map[code] = desc

    cube_index: dict[int, dict[str, Any]] = {}
    for row in cubes_raw:
        if not isinstance(row, dict):
            continue
        pid = row.get("productId")
        if isinstance(pid, int):
            cube_index[pid] = row
        elif isinstance(pid, str) and pid.isdigit():
            cube_index[int(pid)] = row

    return subject_map, cube_index


def keyword_categories(title: str, rules: dict[str, list[str]]) -> list[str]:
    hit: list[str] = []
    t = title.lower()
    for category, keywords in rules.items():
        for kw in keywords:
            if kw.lower() in t:
                hit.append(category)
                break
    return hit


def sanitize_filename(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]", "_", name)


def push_webhook(webhook_url: str, payload: dict[str, Any]) -> None:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "statcan-digest/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20):
        pass


def build_whatsapp_message(target_date: str, digest: dict[str, Any], max_items: int) -> str:
    items = digest.get("items", [])
    total = int(digest.get("total_changed_tables", 0))
    lines = [
        f"StatCan Daily Digest ({target_date})",
        f"Updated tables: {total}",
        "",
    ]

    for item in items[:max_items]:
        title = item.get("title") or f"Table {item.get('product_id')}"
        pid = item.get("product_id")
        url = item.get("download_url") or "N/A"
        lines.append(f"- {title} (Table {pid})")
        lines.append(url)

    if total > max_items:
        lines.append("")
        lines.append(f"... and {total - max_items} more tables in the markdown report.")

    return "\n".join(lines)


def push_whatsapp_twilio(config: Config, body: str) -> str:
    if not config.whatsapp_twilio_account_sid:
        raise ValueError("Missing whatsapp.twilio_account_sid in config.json")
    if not config.whatsapp_from:
        raise ValueError("Missing whatsapp.from in config.json")
    if not config.whatsapp_to:
        raise ValueError("Missing whatsapp.to in config.json")

    token = os.getenv(config.whatsapp_twilio_auth_token_env)
    if not token:
        raise ValueError(
            f"Missing env var {config.whatsapp_twilio_auth_token_env} for Twilio auth token"
        )

    sid = config.whatsapp_twilio_account_sid
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    payload = urllib.parse.urlencode(
        {
            "From": config.whatsapp_from,
            "To": config.whatsapp_to,
            "Body": body,
        }
    ).encode("utf-8")
    auth = base64.b64encode(f"{sid}:{token}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Basic {auth}",
            "User-Agent": "statcan-digest/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            payload = json.loads(raw) if raw else {}
            sid_value = payload.get("sid")
            return str(sid_value) if sid_value else "unknown"
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        raise ValueError(f"Twilio API error {exc.code}: {detail}") from exc


def build_digest(
    changed: list[dict[str, Any]],
    subject_map: dict[str, str],
    cube_index: dict[int, dict[str, Any]],
    category_rules: dict[str, list[str]],
    language: str,
) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    processed_items: list[dict[str, Any]] = []

    for row in changed:
        pid_raw = row.get("productId")
        if pid_raw is None:
            continue
        pid = int(pid_raw)
        meta = cube_index.get(pid, {})
        title = meta.get("cubeTitleEn", "") if language == "en" else meta.get("cubeTitleFr", "")
        if not title:
            title = f"Table {pid}"

        subject_codes = [str(c) for c in meta.get("subjectCode", [])]
        subjects = [subject_map[c] for c in subject_codes if c in subject_map]
        if not subjects:
            subjects = ["Uncategorized"]

        cats = subjects + keyword_categories(title, category_rules)
        seen = set()
        dedup_cats = [c for c in cats if not (c in seen or seen.add(c))]

        url = fetch_full_download_url(pid, language=language)
        item = {
            "product_id": pid,
            "release_time": row.get("releaseTime"),
            "title": title,
            "categories": dedup_cats,
            "download_url": url,
        }
        processed_items.append(item)

        for cat in dedup_cats:
            grouped.setdefault(cat, []).append(item)

    return {
        "generated_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "total_changed_tables": len(processed_items),
        "categories": grouped,
        "items": processed_items,
    }


def write_markdown_report(out_dir: Path, target_date: str, digest: dict[str, Any]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / f"statcan_digest_{sanitize_filename(target_date)}.md"

    lines = [
        f"# Statistics Canada Daily Digest ({target_date})",
        "",
        f"Generated at: {digest['generated_at']}",
        f"Updated tables: {digest['total_changed_tables']}",
        "",
        "## Grouped Download Links",
        "",
    ]

    if not digest["categories"]:
        lines.append("No changed tables found for this date.")
    else:
        for cat, items in sorted(digest["categories"].items(), key=lambda x: x[0].lower()):
            lines.append(f"### {cat}")
            for item in items:
                url = item.get("download_url") or "N/A"
                title = item.get("title") or f"Table {item['product_id']}"
                release_time = item.get("release_time")
                if release_time:
                    lines.append(f"- {title} (Table {item['product_id']}, Released {release_time}): {url}")
                else:
                    lines.append(f"- {title} (Table {item['product_id']}): {url}")
            lines.append("")

    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch daily Statistics Canada updated tables and push grouped download links")
    parser.add_argument("--date", default=str(date.today()), help="Target date in YYYY-MM-DD format")
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="Path to config.json")
    parser.add_argument("--cache-dir", default="data", help="Cache directory for metadata")
    parser.add_argument("--out-dir", default=DEFAULT_OUT_DIR, help="Output directory for digest reports")
    parser.add_argument("--force-refresh-cache", action="store_true", help="Refresh metadata cache from API")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config = load_config(Path(args.config))

    changed = fetch_changed_cubes(args.date)
    subject_map, cube_index = load_or_refresh_cache(Path(args.cache_dir), force_refresh=args.force_refresh_cache)

    digest = build_digest(
        changed=changed,
        subject_map=subject_map,
        cube_index=cube_index,
        category_rules=config.category_rules,
        language=config.language,
    )

    report_path = write_markdown_report(Path(args.out_dir), args.date, digest)
    print(f"[OK] Report written: {report_path}")
    print(f"[OK] Updated tables: {digest['total_changed_tables']}")

    if config.webhook_url:
        try:
            push_webhook(config.webhook_url, digest)
            print("[OK] Webhook push sent")
        except urllib.error.URLError as exc:
            print(f"[WARN] Webhook push failed: {exc}")

    if config.whatsapp_enabled:
        try:
            message = build_whatsapp_message(args.date, digest, max_items=config.whatsapp_max_items)
            sid = push_whatsapp_twilio(config, message)
            print(f"[OK] WhatsApp push sent (sid={sid})")
        except (urllib.error.URLError, ValueError) as exc:
            print(f"[WARN] WhatsApp push failed: {exc}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
