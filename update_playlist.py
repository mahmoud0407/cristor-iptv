#!/usr/bin/env python3
"""
Auto-updating M3U playlist generator optimized for Cristor Mini receivers.
Uses Python standard library only (no external pip packages required).

Outputs:
  - playlist.m3u       : Clean UTF-8 M3U with logos and groups
  - playlist_lite.m3u  : Ultra-light M3U without logos/tvg-id for older mini receivers
  - channels.json      : Structured JSON used by Cloudflare Worker (Xtream API)
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"

USER_AGENT = (
    "Mozilla/5.0 (compatible; CristorIPTVUpdater/1.0; +https://github.com/)"
)

ATTR_RE = re.compile(r'([a-zA-Z0-9_-]+)="([^"]*)"')
QUALITY_SUFFIX_RE = re.compile(r"\s*\(\d{3,4}[pi]\)\s*$", re.IGNORECASE)


def make_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    # Some public broadcaster streams use legacy/self-signed certs;
    # we still keep standard TLS for fetching playlist files separately.
    return ctx


def make_insecure_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


SECURE_SSL = make_ssl_context()
STREAM_SSL = make_insecure_ssl_context()


def fetch_text(url: str, timeout: int = 20, retries: int = 2) -> str:
    last_err: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "*/*",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout, context=SECURE_SSL) as resp:
                data = resp.read()
                return data.decode("utf-8", errors="replace")
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Failed to fetch {url}: {last_err}")


def clean_text(value: str) -> str:
    value = value.replace("\r", " ").replace("\n", " ").strip()
    value = re.sub(r"\s+", " ", value)
    return value


def normalize_url(url: str) -> str:
    return url.strip().rstrip("/")


def normalize_name(name: str) -> str:
    s = QUALITY_SUFFIX_RE.sub("", name).lower()
    s = re.sub(r"[^a-z0-9\u0600-\u06ff]+", "", s)
    return s


def parse_m3u(content: str, default_group: str) -> List[Dict[str, str]]:
    channels: List[Dict[str, str]] = []
    current_meta: Optional[Dict[str, str]] = None

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("#EXTINF:"):
            attrs: Dict[str, str] = {}
            comma_idx = line.rfind(",")
            if comma_idx != -1:
                header_part = line[:comma_idx]
                name = clean_text(line[comma_idx + 1 :])
            else:
                header_part = line
                name = "Channel"

            for key, val in ATTR_RE.findall(header_part):
                attrs[key.lower()] = clean_text(val)

            current_meta = {
                "name": name or "Channel",
                "tvg_id": attrs.get("tvg-id", ""),
                "tvg_logo": attrs.get("tvg-logo", ""),
                "group": default_group,
                "orig_group": attrs.get("group-title", ""),
            }
            continue

        if line.startswith("#"):
            # Skip #EXTM3U, #PLAYLIST, #EXTVLCOPT, #EXTGRP, etc.
            continue

        if current_meta is not None and (
            line.startswith("http://") or line.startswith("https://")
        ):
            entry = dict(current_meta)
            entry["url"] = line
            channels.append(entry)
            current_meta = None

    return channels


def should_exclude(channel: Dict[str, str], exclude_keywords: List[str]) -> bool:
    name_lower = channel["name"].lower()
    for kw in exclude_keywords:
        if kw.lower() in name_lower:
            return True
    return False


def check_stream(
    url: str,
    timeout: int = 5,
    verify_m3u8_content: bool = True,
) -> bool:
    """Return True if the stream URL responds cleanly and looks playable."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
        "Connection": "close",
    }

    # Try lightweight GET with small read (more reliable than HEAD for HLS servers)
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout, context=STREAM_SSL) as resp:
            status = getattr(resp, "status", resp.getcode())
            if status < 200 or status >= 400:
                return False

            content_type = (resp.headers.get("Content-Type") or "").lower()
            is_m3u8 = ".m3u8" in url.lower() or "mpegurl" in content_type

            if verify_m3u8_content and is_m3u8:
                chunk = resp.read(256).decode("utf-8", errors="ignore").lstrip()
                return chunk.startswith("#EXTM3U")

            # For non-HLS streams, reject obvious HTML error pages
            if "text/html" in content_type:
                return False
            return True
    except urllib.error.HTTPError as exc:
        # 405/403 from anti-bot on HEAD/GET shouldn't happen on open streams, treat as offline
        return exc.code in (206,)
    except Exception:
        return False


def filter_and_check_source(
    channels: List[Dict[str, str]],
    source_cfg: Dict,
    global_cfg: Dict,
    seen_urls: Set[str],
    seen_ids: Set[str],
    seen_names: Set[str],
) -> Tuple[List[Dict[str, str]], Dict[str, int]]:
    exclude_keywords = global_cfg.get("exclude_keywords", [])
    max_channels = int(source_cfg.get("max_channels", 50))
    hc_cfg = global_cfg.get("health_check", {})
    do_check = bool(hc_cfg.get("enabled", True) and source_cfg.get("health_check", True))
    timeout = int(hc_cfg.get("timeout_seconds", 5))
    max_workers = int(hc_cfg.get("max_workers", 20))
    verify_m3u8 = bool(hc_cfg.get("verify_m3u8_content", True))

    stats = {
        "fetched": len(channels),
        "excluded": 0,
        "duplicates": 0,
        "offline": 0,
        "kept": 0,
    }

    candidates: List[Dict[str, str]] = []
    # Local de-duplication before health checks
    local_urls: Set[str] = set()
    local_ids: Set[str] = set()
    local_names: Set[str] = set()

    for ch in channels:
        if should_exclude(ch, exclude_keywords):
            stats["excluded"] += 1
            continue

        norm_u = normalize_url(ch["url"])
        tvg_id = ch.get("tvg_id", "").strip().lower()
        norm_n = normalize_name(ch["name"])

        if (
            norm_u in seen_urls
            or norm_u in local_urls
            or (tvg_id and (tvg_id in seen_ids or tvg_id in local_ids))
            or (norm_n and (norm_n in seen_names or norm_n in local_names))
        ):
            stats["duplicates"] += 1
            continue

        local_urls.add(norm_u)
        if tvg_id:
            local_ids.add(tvg_id)
        if norm_n:
            local_names.add(norm_n)
        candidates.append(ch)

    if not do_check:
        selected = candidates[:max_channels]
    else:
        # Check a small buffer over max_channels to fill quota when some streams are dead
        selected = []
        pool_limit = min(len(candidates), max(max_channels * 3, max_channels + 40))
        to_check = candidates[:pool_limit]

        # Preserve original order by storing results keyed by index
        results: Dict[int, bool] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            future_map = {
                ex.submit(check_stream, ch["url"], timeout, verify_m3u8): idx
                for idx, ch in enumerate(to_check)
            }
            for fut in concurrent.futures.as_completed(future_map):
                idx = future_map[fut]
                try:
                    results[idx] = bool(fut.result())
                except Exception:
                    results[idx] = False

        for idx, ch in enumerate(to_check):
            if results.get(idx, False):
                if len(selected) < max_channels:
                    selected.append(ch)
            else:
                stats["offline"] += 1

    for ch in selected:
        seen_urls.add(normalize_url(ch["url"]))
        tvg_id = ch.get("tvg_id", "").strip().lower()
        norm_n = normalize_name(ch["name"])
        if tvg_id:
            seen_ids.add(tvg_id)
        if norm_n:
            seen_names.add(norm_n)

    stats["kept"] = len(selected)
    return selected, stats


def sanitize_attr(val: str) -> str:
    return val.replace('"', "'").replace(",", " ").strip()


def sanitize_name(val: str) -> str:
    return val.replace("\r", " ").replace("\n", " ").strip()


def write_m3u_standard(channels: List[Dict[str, str]], path: Path) -> None:
    lines = ["#EXTM3U"]
    for ch in channels:
        parts = ["#EXTINF:-1"]
        if ch.get("tvg_id"):
            parts.append(f'tvg-id="{sanitize_attr(ch["tvg_id"])}"')
        if ch.get("tvg_logo"):
            parts.append(f'tvg-logo="{sanitize_attr(ch["tvg_logo"])}"')
        parts.append(f'group-title="{sanitize_attr(ch["group"])}"')
        lines.append(f'{" ".join(parts)},{sanitize_name(ch["name"])}')
        lines.append(ch["url"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_m3u_lite(channels: List[Dict[str, str]], path: Path) -> None:
    """Minimal M3U without tvg-id/tvg-logo for older Cristor mini firmware."""
    lines = ["#EXTM3U"]
    for ch in channels:
        grp = sanitize_attr(ch["group"])
        name = sanitize_name(ch["name"])
        lines.append(f'#EXTINF:-1 group-title="{grp}",{name}')
        lines.append(ch["url"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_channels_json(
    channels: List[Dict[str, str]],
    playlist_name: str,
    path: Path,
) -> None:
    categories: List[Dict[str, str]] = []
    cat_map: Dict[str, str] = {}

    streams: List[Dict] = []
    for idx, ch in enumerate(channels, start=1):
        grp = ch["group"]
        if grp not in cat_map:
            cat_id = str(len(categories) + 1)
            cat_map[grp] = cat_id
            categories.append(
                {
                    "category_id": cat_id,
                    "category_name": grp,
                    "parent_id": 0,
                }
            )
        streams.append(
            {
                "id": idx,
                "name": ch["name"],
                "logo": ch.get("tvg_logo", ""),
                "tvg_id": ch.get("tvg_id", ""),
                "group": grp,
                "category_id": cat_map[grp],
                "url": ch["url"],
            }
        )

    payload = {
        "playlist_name": playlist_name,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "total": len(streams),
        "categories": categories,
        "channels": streams,
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    if not CONFIG_PATH.exists():
        print(f"ERROR: Missing config file at {CONFIG_PATH}", file=sys.stderr)
        return 1

    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    sources = config.get("sources", [])
    total_cap = int(config.get("total_max_channels", 400))
    playlist_name = config.get("playlist_name", "Cristor Free IPTV")

    seen_urls: Set[str] = set()
    seen_ids: Set[str] = set()
    seen_names: Set[str] = set()
    final_channels: List[Dict[str, str]] = []

    print(f"Updating '{playlist_name}' from {len(sources)} sources (cap={total_cap})...")
    for src in sources:
        if len(final_channels) >= total_cap:
            print(f"  [SKIP] {src['name']}: total cap ({total_cap}) reached")
            break

        name = src["name"]
        url = src["url"]
        try:
            raw = fetch_text(url)
            parsed = parse_m3u(raw, default_group=name)
            kept, stats = filter_and_check_source(
                parsed, src, config, seen_urls, seen_ids, seen_names
            )
            remaining = total_cap - len(final_channels)
            if len(kept) > remaining:
                kept = kept[:remaining]
                stats["kept"] = len(kept)
            final_channels.extend(kept)
            print(
                f"  [OK] {name:<14} fetched={stats['fetched']:<4} "
                f"excl={stats['excluded']:<3} dup={stats['duplicates']:<3} "
                f"offline={stats['offline']:<3} kept={stats['kept']}"
            )
        except Exception as exc:
            print(f"  [WARN] {name}: {exc}", file=sys.stderr)

    if not final_channels:
        print("ERROR: No channels collected; keeping existing output files.", file=sys.stderr)
        return 1

    write_m3u_standard(final_channels, ROOT / "playlist.m3u")
    write_m3u_lite(final_channels, ROOT / "playlist_lite.m3u")
    write_channels_json(final_channels, playlist_name, ROOT / "channels.json")

    print(f"\nDone! Total channels saved: {len(final_channels)}")
    print(f"  - {ROOT / 'playlist.m3u'}")
    print(f"  - {ROOT / 'playlist_lite.m3u'}")
    print(f"  - {ROOT / 'channels.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
