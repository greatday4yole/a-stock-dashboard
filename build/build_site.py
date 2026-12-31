#!/usr/bin/env python3
"""Build the public static site served by GitHub Pages."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

STATIC_FILES = (
    "index.html",
    "styles.css",
    "app.js",
    "autopilot.html",
    "autopilot.js",
    "vendor/echarts.min.js",
)
RESERVED_SNAPSHOTS = {"manifest.json", "manifest-export.json", "verify.json"}


def log(message: str) -> None:
    print(f"[build] {message}", flush=True)


def write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )


def rewrite_html(html: str, is_autopilot: bool) -> str:
    html = html.replace(
        'content="width=device-width, initial-scale=1"',
        'content="width=device-width, initial-scale=1, minimum-scale=1"',
    )
    html = html.replace('href="/styles.css', 'href="styles.css')
    html = html.replace('href="/autopilot.html', 'href="autopilot.html')
    html = html.replace('href="/"', 'href="./"')
    html = html.replace('src="/vendor/', 'src="vendor/')
    html = html.replace('src="/app.js', 'src="app.js')
    html = html.replace('src="/autopilot.js', 'src="autopilot.js')
    # Personal notes are intentionally not published. Keep the surrounding
    # sentence but drop the dangling link.
    html = re.sub(r'<a href="/notes/[^"]+"[^>]*>([^<]*)</a>', r"\1", html)
    if 'name="robots"' not in html:
        html = html.replace(
            "</head>",
            '  <meta name="robots" content="noindex,nofollow" />\n  </head>',
        )
    if "static-api-shim.js" not in html:
        html = html.replace(
            "</head>",
            '  <script src="static-api-shim.js"></script>\n  </head>',
        )
    return html


def copy_static(source: Path, out: Path) -> None:
    for relative in STATIC_FILES:
        src = source / relative
        if not src.is_file():
            raise SystemExit(f"missing static asset: {src}")
        dst = out / relative
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    for page in ("index.html", "autopilot.html"):
        path = out / page
        path.write_text(
            rewrite_html(path.read_text(encoding="utf-8"), page == "autopilot.html"),
            encoding="utf-8",
        )


def validate_stock_list(static_api: Path) -> None:
    path = static_api / "quotes.json"
    if not path.is_file():
        raise SystemExit("missing required public stock snapshot: quotes.json")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"unreadable public stock snapshot: {exc}") from exc
    positions = payload.get("positions") if isinstance(payload, dict) else None
    if not isinstance(positions, list) or not positions:
        raise SystemExit("public stock snapshot contains no positions; refusing to publish")


def validate_portfolio_registry(static_api: Path) -> None:
    path = static_api / "portfolios.json"
    if not path.is_file():
        raise SystemExit("missing required portfolio registry: portfolios.json")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"unreadable portfolio registry: {exc}") from exc
    portfolios = payload.get("portfolios") if isinstance(payload, dict) else None
    if not isinstance(portfolios, list) or not portfolios:
        raise SystemExit("portfolio registry is empty; refusing to publish")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build public static dashboard")
    parser.add_argument("--source", default="dashboard")
    parser.add_argument("--out", default="site")
    parser.add_argument("--export-dir", default="export", help="directory containing static-api/*.json")
    parser.add_argument("--previous", default="", help="previous public static-api cache")
    parser.add_argument("--full", action="store_true", help="mark this build as a full refresh")
    args = parser.parse_args()

    source = Path(args.source)
    out = Path(args.out)
    export_dir = Path(args.export_dir) / "static-api"
    previous = Path(args.previous) if args.previous else None

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)

    log("copying static assets")
    copy_static(source, out)
    overrides = Path("build/static-overrides.css")
    if overrides.is_file():
        css_path = out / "styles.css"
        css_path.write_text(
            css_path.read_text(encoding="utf-8") + "\n" + overrides.read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    shim = Path("build/static-api-shim.js")
    if not shim.is_file():
        raise SystemExit(f"missing shim: {shim}")
    shutil.copy2(shim, out / "static-api-shim.js")

    static_api = out / "static-api"
    static_api.mkdir(parents=True, exist_ok=True)

    fresh_count = 0
    kept_previous: list[str] = []
    if not export_dir.is_dir():
        raise SystemExit(f"missing export directory: {export_dir}")
    for path in sorted(export_dir.glob("*.json")):
        if path.name in RESERVED_SNAPSHOTS:
            continue
        key_name = path.name[: -len(".json")]
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            log(f"skip unreadable export: {path.name}")
            continue
        previous_file = previous / "static-api" / path.name if previous else None
        if (
            isinstance(payload, dict)
            and payload.get("error_code") == "STATIC_EXPORT_FAILED"
            and previous_file
            and previous_file.is_file()
        ):
            shutil.copy2(previous_file, static_api / path.name)
            kept_previous.append(key_name)
        else:
            write_json(static_api / path.name, payload)
            fresh_count += 1

    # Fast runs skip slow endpoints; reuse the latest public plaintext snapshot.
    # The cache namespace is deliberately separate from the retired encrypted one.
    if previous and (previous / "static-api").is_dir():
        for previous_file in sorted((previous / "static-api").glob("*.json")):
            if previous_file.name in RESERVED_SNAPSHOTS:
                continue
            target = static_api / previous_file.name
            if not target.exists():
                shutil.copy2(previous_file, target)
                kept_previous.append(previous_file.name[: -len(".json")])

    validate_stock_list(static_api)
    validate_portfolio_registry(static_api)

    verify_payload = {
        "ok": True,
        "site": "a-stock-dashboard",
        "version": 2,
        "public": True,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    write_json(static_api / "verify.json", verify_payload)

    manifest_keys = sorted(
        path.name[: -len(".json")]
        for path in static_api.glob("*.json")
        if path.name not in RESERVED_SNAPSHOTS
    )
    manifest = {
        "generated_at": verify_payload["generated_at"],
        "full": bool(args.full),
        "public": True,
        "count": len(manifest_keys),
        "keys": manifest_keys,
    }
    write_json(static_api / "manifest.json", manifest)

    (out / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    (out / "404.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>未找到</title>'
        '<p>页面不存在。<a href="./">返回持仓行情</a></p>',
        encoding="utf-8",
    )

    log(
        f"built {out} fresh={fresh_count} reused={len(set(kept_previous))} "
        f"keys={len(manifest_keys)} full={bool(args.full)} public=true"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
