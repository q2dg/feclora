#!/usr/bin/env python3
"""Validate local documentation links, guide assets and optional external URLs.

External checks fail only for definitive missing-resource responses (404/410);
transient network failures and provider-side blocking are reported as warnings.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
WEBSITE = ROOT / "website"
MARKDOWN_LINK = re.compile(r"!?(?:\[[^\]]*\])\(([^)\s]+)(?:\s+[^)]*)?\)")
REFERENCE_LINK = re.compile(r"^\s*\[[^\]]+\]:\s*(\S+)", re.MULTILINE)
HTML_ATTR = re.compile(r"\b(?:href|src)\s*=\s*(['\"])(.*?)\1", re.IGNORECASE)
LIQUID_PATH = re.compile(r"""\{\{\s*['\"]([^'\"]+)['\"]""")
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,}).*$", re.MULTILINE)


def without_code(text: str) -> str:
    lines = text.splitlines()
    result: list[str] = []
    fence_char = None
    fence_size = 0
    for line in lines:
        match = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if match:
            token = match.group(1)
            if fence_char is None:
                fence_char, fence_size = token[0], len(token)
            elif token[0] == fence_char and len(token) >= fence_size:
                fence_char, fence_size = None, 0
            continue
        if fence_char is None:
            result.append(line)
    return "\n".join(result)


def source_candidate(source: Path, raw: str) -> Path | None:
    raw = raw.strip().strip("<>")
    liquid = LIQUID_PATH.search(raw)
    if liquid:
        raw = liquid.group(1)
    if not raw or "{{" in raw or raw.startswith(("#", "http:", "https:", "mailto:", "tel:", "data:", "javascript:")):
        return None
    parsed = urlsplit(raw)
    if parsed.scheme or parsed.netloc:
        return None
    target = unquote(parsed.path)
    if not target:
        return None
    if target.startswith("/"):
        relative = Path(target.lstrip("/"))
        if relative.suffix.lower() == ".html":
            relative = relative.with_suffix(".md")
        candidates = (WEBSITE / relative, DOCS / relative)
        candidate = next((path for path in candidates if path.exists()), candidates[0])
    elif source.is_relative_to(WEBSITE):
        relative = source.relative_to(WEBSITE).parent / target
        if relative.suffix.lower() == ".html":
            relative = relative.with_suffix(".md")
        candidates = (DOCS / relative, WEBSITE / relative)
        candidate = next((path for path in candidates if path.exists()), candidates[0])
    else:
        candidate = source.parent / target
    candidate = candidate.resolve()
    try:
        candidate.relative_to(ROOT.resolve())
    except ValueError:
        return None
    if candidate.suffix.lower() == ".html":
        markdown = candidate.with_suffix(".md")
        if markdown.is_file():
            candidate = markdown
    if candidate.is_dir():
        candidate = candidate / "index.md"
    return candidate


HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)
HTML_ID = re.compile(r"\b(?:id|name)\s*=\s*[^\w-]*([\w-]+)", re.IGNORECASE)


def heading_anchors(text: str) -> set[str]:
    """Return common Markdown heading slugs."""
    anchors: set[str] = set(HTML_ID.findall(text))
    counts: dict[str, int] = {}
    for match in HEADING.finditer(text):
        heading = re.sub(r"<[^>]+>", "", match.group(1))
        slug = re.sub(r"[^\w\- ]", "", heading.lower(), flags=re.UNICODE)
        slug = re.sub(r"\s+", "-", slug.strip())
        if slug:
            count = counts.get(slug, 0)
            counts[slug] = count + 1
            anchors.add(slug if count == 0 else f"{slug}-{count}")
    return anchors


def check_external_url(url: str, *, timeout: float = 10.0) -> tuple[str, str]:
    """Check an external URL; only definitive missing-resource responses fail CI."""
    headers = {"User-Agent": "Feclora-documentation-link-check/1.0"}
    try:
        with urlopen(Request(url, headers=headers, method="HEAD"), timeout=timeout):
            return "ok", "reachable"
    except HTTPError as exc:
        status = exc.code
        exc.close()
        if status in {404, 410}:
            return "broken", f"HTTP {status}"
        if status in {405, 501}:
            # Some otherwise healthy documentation hosts do not implement HEAD.
            try:
                request = Request(url, headers={**headers, "Range": "bytes=0-0"}, method="GET")
                with urlopen(request, timeout=timeout):
                    return "ok", "reachable via GET"
            except HTTPError as get_exc:
                get_status = get_exc.code
                get_exc.close()
                if get_status in {404, 410}:
                    return "broken", f"HTTP {get_status}"
                return "warning", f"GET inconclusive (HTTP {get_status})"
            except (OSError, URLError, TimeoutError) as get_exc:
                return "warning", f"GET inconclusive ({get_exc})"
        return "warning", f"inconclusive (HTTP {exc.code})"
    except (OSError, URLError, TimeoutError) as exc:
        return "warning", f"inconclusive ({exc})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-external", action="store_true",
        help="probe external HTTP(S) links; transient/network errors are warnings",
    )
    parser.add_argument("--external-timeout", type=float, default=10.0)
    args = parser.parse_args(argv)
    errors: list[str] = []
    warnings: list[str] = []
    external_urls: set[str] = set()
    # Validate root-level project guidance as well as the published site.
    # README and contributor instructions frequently contain the links operators use first.
    documentation_files = sorted({
        *DOCS.rglob("*.md"), *DOCS.rglob("*.html"),
        *WEBSITE.rglob("*.md"), *WEBSITE.rglob("*.html"),
        *ROOT.glob("*.md"),
    })
    checked_links = 0
    for source in documentation_files:
        text = without_code(source.read_text(encoding="utf-8"))
        targets = [m.group(1) for m in MARKDOWN_LINK.finditer(text)]
        targets += [m.group(1) for m in REFERENCE_LINK.finditer(text)]
        targets += [m.group(2) for m in HTML_ATTR.finditer(text)]
        for raw in targets:
            cleaned = raw.strip().strip("<>")
            liquid = LIQUID_PATH.search(cleaned)
            if liquid:
                cleaned = liquid.group(1)
            parsed = urlsplit(cleaned)
            if args.check_external and parsed.scheme in {"http", "https"} and parsed.netloc:
                # The project's own Pages URLs are checked after deployment, not
                # during the pre-deployment build that necessarily sees the old site.
                if parsed.hostname != "q2dg.github.io":
                    external_urls.add(cleaned)
                continue
            candidate = source if not parsed.path and parsed.fragment else source_candidate(source, cleaned)
            if candidate is None:
                continue
            checked_links += 1
            if not candidate.is_file():
                relative = source.relative_to(ROOT)
                errors.append(f"{relative}: broken local link/asset: {raw}")
                continue
            if parsed.fragment and candidate.suffix.lower() in {".md", ".html"}:
                target_text = without_code(candidate.read_text(encoding="utf-8"))
                if unquote(parsed.fragment) not in heading_anchors(target_text):
                    relative = source.relative_to(ROOT)
                    errors.append(f"{relative}: broken local anchor: {raw}")

    guide_index = DOCS / "GUIDES.md"
    if guide_index.is_file():
        guide_text = guide_index.read_text(encoding="utf-8")
        cards = re.findall(r'<article\s+class="guide-card">(.*?)</article>', guide_text, re.DOTALL)
        for number, card in enumerate(cards, start=1):
            image_match = re.search(r'<img\b[^>]*\bsrc="([^"]+)"', card, re.IGNORECASE)
            alt_match = re.search(r'<img\b[^>]*\balt="([^"]+)"', card, re.IGNORECASE)
            link_match = re.search(r'<a\b[^>]*\bhref="([^"]+)"', card, re.IGNORECASE)
            if not image_match:
                errors.append(f"docs/GUIDES.md: guide card {number} has no illustration")
            if not alt_match or not alt_match.group(1).strip():
                errors.append(f"docs/GUIDES.md: guide card {number} has no descriptive image alt text")
            if not link_match:
                errors.append(f"docs/GUIDES.md: guide card {number} has no destination link")
        if not cards:
            errors.append("docs/GUIDES.md: no guide cards found")

    external_checked = 0
    if args.check_external:
        for url in sorted(external_urls):
            status, detail = check_external_url(url, timeout=args.external_timeout)
            if status == "broken":
                errors.append(f"external link returns {detail}: {url}")
            elif status == "warning":
                warnings.append(f"external link could not be verified ({detail}): {url}")
            else:
                external_checked += 1

    for warning in warnings:
        print(f"Documentation link warning: {warning}")

    if errors:
        print("Documentation validation failed:")
        for error in errors:
            print(f"  - {error}")
        return 1
    print(f"Documentation validation passed: {len(documentation_files)} documentation files, "
          f"{checked_links} local links/assets, {external_checked} verified external links, "
          f"{len(warnings)} external-link warnings, and "
          f"{len(cards) if guide_index.is_file() else 0} illustrated guide cards.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
