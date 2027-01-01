#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
"""Pre-push clean-room & GPL-2.0 compliance gate for xp3-cfw.

Ensures zero manufacturer binaries, zero sourceless precompiled binaries,
zero oversized blobs, zero third-party commercial LUTs/trademarks, and zero
leaked local usernames/paths exist outside gitignored working folders
(`build/`, `inputs/`).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

IGNORED_DIRS = {"build", "inputs", "dist", "samples", "__pycache__", ".git", ".venv"}
FORBIDDEN_EXTS = {".dat", ".cube", ".raf", ".jpg", ".jpeg", ".png", ".zip", ".log"}

# Only binaries with checked-in verbatim Corresponding Source in this repository are allowed.
ALLOWED_IMAGES = {
    "assets/previews/eros_7_filmboxes_preview.jpg",
    "assets/previews/aspect_modes_preview.jpg",
    "assets/previews/halation_preview.jpg",
    "assets/previews/light_leak_preview.jpg",
    "assets/previews/date_stamp_preview.jpg",
    "assets/previews/beauty_slim_preview.jpg",
    "assets/previews/color_engine_v2_preview.jpg",
    "assets/previews/silver_grain_zero_grid_preview.jpg",
    "assets/previews/film_strength_preview.jpg",
    "assets/previews/xp3look_16slot_preview.jpg",
}
ALLOWED_BINS = {
    "assets/loader/gfx100s-fireware/packed-stage.bin",
}

# Exact allowlist for intentional CJK strings:
# - tools/xp3_build.py & tests/verify_unicorn.py: in-camera GB2312 Simplified Chinese UI menu & tip tables.
# - LEGAL.zh-CN.md / SAFETY.zh-CN.md / README.md: Simplified Chinese primary docs & legal notices.
# - README.en.md / SAFETY.md / LEGAL.md: bilingual language switcher link label only.
# - examples/looks_template.json: bilingual template showing GB2312 Chinese menu lines.
# - assets/loader/gfx100s-fireware/packed_stage.S: verbatim upstream GPL-2.0 Corresponding Source.
ALLOWED_CJK_FILES = {
    "tools/xp3_build.py",
    "tests/verify_unicorn.py",
    "examples/looks_template.json",
    "LEGAL.md",
    "LEGAL.zh-CN.md",
    "README.md",
    "README.en.md",
    "SAFETY.md",
    "SAFETY.zh-CN.md",
    "assets/loader/gfx100s-fireware/packed_stage.S",
    ".github/ISSUE_TEMPLATE/config.yml",
    ".github/ISSUE_TEMPLATE/bug_report.yml",
    ".github/ISSUE_TEMPLATE/takedown_notice.yml",
    ".github/PULL_REQUEST_TEMPLATE.md",
}

REQUIRED_DOCS = (
    "LICENSE",
    "LEGAL.md",
    "LEGAL.zh-CN.md",
    "README.md",
    "README.en.md",
    "SAFETY.md",
    "SAFETY.zh-CN.md",
    "THIRD_PARTY_NOTICES.md",
    ".gitignore",
    ".github/ISSUE_TEMPLATE/config.yml",
    ".github/ISSUE_TEMPLATE/bug_report.yml",
    ".github/ISSUE_TEMPLATE/takedown_notice.yml",
    ".github/PULL_REQUEST_TEMPLATE.md",
    "LICENSES/PolyForm-Noncommercial-1.0.0.txt",
    "LICENSES/MITNC-1.0.txt",
    "LICENSES/GPL-2.0-only.txt",
    "LICENSES/MIT.txt",
    "LICENSES/Apache-2.0.txt",
    "LICENSES/BSD-3-Clause.txt",
    "assets/fonts/OFL.txt",
    "assets/loader/early_led_arm.S",
    "assets/loader/fujimod/LICENSE",
    "assets/loader/fujimod/README.md",
    "assets/loader/gfx100s-fireware/LICENSE",
    "assets/loader/gfx100s-fireware/README.md",
    "assets/loader/gfx100s-fireware/packed_stage.S",
    "assets/loader/gfx100s-fireware/packed-stage.bin",
)
MAX_FILE_BYTES = 512 * 1024
ALLOWED_LARGE_ASSETS = {"assets/fonts/Lato-Bold.ttf"}

# Only allow plain-text outbound link guidance to external physical film simulator in README docs.
ALLOWED_EXTERNAL_GUIDE_REFS = {
    "README.md": {"spektrafilm"},
    "README.en.md": {"spektrafilm"},
}
FORBIDDEN_PATTERNS = [
    (re.compile(r"[a-zA-Z]:[/\\]+Users[/\\]+", re.IGNORECASE), "local Windows user path"),
    (re.compile(r"(?<![A-Za-z0-9_])/(?:Users|home)/[A-Za-z0-9._-]+", re.IGNORECASE), "local Unix home path"),
    (
        re.compile(
            r"\b(?:cinestill|800t|kodachrome|portra|fortia|forte|xpan|hasselblad|akira|frgmt|fragment|spektrafilm|"
            r"contax|ricoh|klasse|olympus|mju|finepix|ixus|cescqh|xh1_ultimate|dxo)\b",
            re.IGNORECASE,
        ),
        "third-party trademark/unlicensed reference",
    ),
]
EXTRA_DENY_FILE = ROOT / ".repo_clean_extra_deny.txt"
CJK_PATTERN = re.compile(r"[\u4e00-\u9fff]")


def load_extra_patterns() -> list[tuple[re.Pattern[str], str]]:
    """Load optional local-only gitignored deny regexes without storing personal tokens in git."""
    if not EXTRA_DENY_FILE.exists():
        return []
    out: list[tuple[re.Pattern[str], str]] = []
    for raw in EXTRA_DENY_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        out.append((re.compile(line, re.IGNORECASE), "local extra deny rule"))
    return out


def check_image_metadata(path: Path, rel: str) -> list[str]:
    """Ensure preview JPEGs contain zero EXIF/XMP/IPTC/Comment privacy metadata."""
    raw = path.read_bytes()
    errs: list[str] = []
    if b"\xff\xe1" in raw:
        errs.append(f"{rel}: contains JPEG APP1 (EXIF/XMP) metadata segment")
    if b"\xff\xed" in raw:
        errs.append(f"{rel}: contains JPEG APP13 (IPTC/Photoshop) metadata segment")
    if b"\xff\xfe" in raw:
        errs.append(f"{rel}: contains JPEG COM comment segment")
    if b"xmpmeta" in raw or b"http://ns.adobe.com/xap" in raw:
        errs.append(f"{rel}: contains embedded XMP payload")
    return errs


def main() -> int:
    errors: list[str] = []
    patterns = FORBIDDEN_PATTERNS + load_extra_patterns()

    for req in REQUIRED_DOCS:
        if not (ROOT / req).exists():
            errors.append(f"Missing required compliance file: {req}")

    for path in sorted(ROOT.rglob("*")):
        rel = path.relative_to(ROOT).as_posix()
        if any(part in IGNORED_DIRS for part in path.parts):
            continue
        if path.is_dir():
            continue
        if rel == ".repo_clean_extra_deny.txt":
            continue

        if path.stat().st_size > MAX_FILE_BYTES and rel not in ALLOWED_LARGE_ASSETS:
            errors.append(f"File exceeds {MAX_FILE_BYTES} B limit: {rel} ({path.stat().st_size} B)")

        ext = path.suffix.lower()
        if ext in FORBIDDEN_EXTS and rel not in ALLOWED_IMAGES:
            errors.append(f"Forbidden asset extension: {rel}")
        if rel in ALLOWED_IMAGES:
            errors.extend(check_image_metadata(path, rel))
        if ext == ".bin" and rel not in ALLOWED_BINS:
            errors.append(f"Unexpected binary outside allowlist: {rel}")

        if rel == "tests/repo_clean_check.py":
            continue
        if ext in {".py", ".c", ".h", ".s", ".md", ".txt", ".json", ".rs", ".yml", ".yaml", ""}:
            text = path.read_text(encoding="utf-8", errors="replace")
            for pat, reason in patterns:
                m = pat.search(text)
                if m:
                    allowed = ALLOWED_EXTERNAL_GUIDE_REFS.get(rel, set())
                    if m.group(0).lower() in allowed:
                        continue
                    errors.append(f"{rel}: matched {reason} ({m.group(0)!r})")
            if rel not in ALLOWED_CJK_FILES:
                m_cjk = CJK_PATTERN.search(text)
                if m_cjk:
                    errors.append(f"{rel}: unexpected non-ASCII CJK character ({m_cjk.group(0)!r})")

    if errors:
        print("CLEAN-ROOM CHECK FAILED:")
        for e in errors:
            print(f"  - {e}")
        return 1

    print(f"[PASS] repo_clean_check passed cleanly on {ROOT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
