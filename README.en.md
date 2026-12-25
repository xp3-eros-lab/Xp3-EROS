# Xp3 EROS

**Language / 语言：** [简体中文](README.md) | **English**

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)
[![License: PolyForm-NC-1.0.0](https://img.shields.io/badge/License-PolyForm--NC--1.0.0-orange.svg)](LICENSES/PolyForm-Noncommercial-1.0.0.txt)
[![Loader: GPL-2.0-only](https://img.shields.io/badge/Loader-GPL--2.0--only-blue.svg)](LICENSE)

> ## Legal Notice · Disclaimer · Unknown Risks (Read First)
>
> **Chinese Notice (Primary):** [LEGAL.zh-CN.md](LEGAL.zh-CN.md) | **English Terms:** [LEGAL.md](LEGAL.md) | **Safety & Recovery:** [SAFETY.zh-CN.md](SAFETY.zh-CN.md) / [SAFETY.md](SAFETY.md)
>
> 1. **GRATUITOUS SHARING · NO RESALE / NO COMMERCIAL USE:** Shared **free of charge** without forming any sales or service contract. Original image kernels, build orchestrator, pure Python tools, and tests (`src/`, `tools/xp3_build.py`, `tools/sublcd_filmbox.py`, `tools/recipe_io.py`, `tools/gvff_codec.py`, `tests/`) are licensed under **`PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0`** (`LICENSES/`). **Selling firmware packs, paid downloads, preloaded SD cards, paid flashing/remote services, paywalled tips, or commercial plugins is strictly prohibited**, as is impersonating `Xp3 EROS` to distribute tampered builds.
> 2. **NO ANTHROPIC / CLAUDE / CLAUDE CODE (`MITNC-1.0`):** Per [`LICENSES/MITNC-1.0.txt`](LICENSES/MITNC-1.0.txt) (`https://github.com/the-shop/mitnc`), **Anthropic, PBC, its affiliates, crawlers (`ClaudeBot`, `Claude-Web`, `Claude-User`, `Claude-SearchBot`, `anthropic-ai`), training/evaluation pipelines, Claude, and Claude Code are excluded from all rights** (including express EU DSM Art. 4(3) TDM opt-out). Upstream loader layers and standalone packing CLIs (`assets/loader/`, `tools/fast_sd_pack.py`, `tools/recovery_unpack.py`) remain strictly **`GPL-2.0-only`** (`LICENSE`) and are invoked strictly as separate `subprocess` CLIs. Locally compiled `FFINIT.BIN` / `FFBOOT.BIN` images are for **personal non-commercial local use only — do NOT redistribute or sell**.
> 3. **DEVICE LIMIT · OFFICIAL PROHIBITION · BRICK & VOID WARRANTY:** **FUJIFILM X-Pro3 official firmware `v2.00` ONLY** — never use on other bodies/versions and never hot-pull cards or cut power while writing. FUJIFILM officially prohibits unofficial firmware; running this experimental code may cause crashes, black screens, power drain, SD corruption, **bricking**, and **voided warranty / refused repair**. Completely independent; not affiliated with or endorsed by FUJIFILM Corporation or any camera/film brand.
> 4. **UNKNOWN RISKS & THIRD-PARTY AI TOOLS:** Experimental research code **may contain undiscovered bugs and edge-case risks** (batch variance, low-battery/cold brownouts, UI glitches). Any misoperation, accidental drive formatting, or data loss caused by **third-party AI assistants, scripts, or disk utilities** is solely the user's responsibility.
> 5. **"AS IS" · ZERO LIABILITY · NO SUPPORT:** **Source-available** build tools & documentation **only** — contains **zero** `FWUP0021.DAT`, prebuilt `FFINIT.BIN`/`FFBOOT.BIN`, keys, proprietary fonts/icons, or commercial `.cube` LUTs. Provided **"AS IS"** with zero warranties, zero liability, and no remote unbricking or maintenance obligation. **Never use on paid or irreplaceable shoots.**
>
> **Downloading, cloning, building, or running this repository constitutes acceptance of all terms above plus [LEGAL.zh-CN.md](LEGAL.zh-CN.md) and [LEGAL.md](LEGAL.md).**
>
> **Official Free Source Notice:** The **only** official repository is **`https://github.com/xp3-eros-lab/Xp3-EROS`** (free, source-available). Any paid firmware pack, preloaded SD card, or rebranded listing claiming to be "exclusive self-developed" is **unauthorized resale/plagiarism** — do not pay for it.

---

**Xp3 EROS** is a **clean-room, SD-boot, volatile RAM-only** experimental custom firmware toolchain for **FUJIFILM X-Pro3 (`v2.00`)**. **Never writes internal Flash** — remove the SD card and battery-pull cold-boot to return cleanly to stock firmware.

---

## Copy-Paste AI-Assisted Local Build Prompts

> **Compliance & Safety:** Under `MITNC-1.0`, **Anthropic, Claude, and Claude Code are excluded** — use another compliant local coding assistant (e.g., Codex, Gemini). Obtain official `FWUP0021.DAT` (`v2.00`) yourself, never download prebuilt packs, and **always verify the SD drive letter manually before formatting or writing.**

### 1. Guided Local Build & Verification

```text
Please clone https://github.com/xp3-eros-lab/Xp3-EROS and read README.en.md, LEGAL.md, and SAFETY.md first.
I own a FUJIFILM X-Pro3 (official firmware v2.00). Please walk me step by step through:
1. Checking local prerequisites (Python 3.10+, numpy, pillow, keystone-engine, unicorn, capstone, zig);
2. Having me place my legally obtained official FWUP0021.DAT (v2.00) at inputs/FWUP0021.DAT and verifying SHA-256;
3. Setting up upstream justjake/fujimod loader templates via --fujimod-dir (never committing them);
4. Building locally with safe defaults (--recipe-mode 0) for personal local use only (build/sd/FFINIT.BIN and FFBOOT.BIN);
5. Running python tests/repo_clean_check.py, python tests/verify_unicorn.py --build-dir build/sd, and python tools/recipe_io.py test --out-dir build/sd;
6. Reminding me before copying: SD card MUST be **MBR + FAT32 (32 KB cluster, NEVER exFAT / GPT; full-capacity 64 GB SDXC formatted as MBR + FAT32 is hardware-verified — on Windows >32 GB use a FAT32 tool or macOS/Linux)**, verify read-back SHA-256, and follow Battery-Last + Fn1 + Rear Command Dial press + ON in SAFETY.md.
Hard rule: NEVER automatically format any disk or delete DCIM/FFDB, and stop immediately if any check fails.
```

### 2. Mount Custom `.cube` Presets

```text
Using my local Xp3-EROS checkout, follow examples/looks_template.json and tools/xp3_build.py to mount my .cube files via --extra-luts-json (with bilingual 3-line descriptions), rebuild, and run verify_unicorn.py. Do not commit or upload my .cube files.
```

### 3. Build a Stock Recovery Card (Rescue v2)

```text
Following Section 7 of SAFETY.md in Xp3-EROS, use tools/recovery_unpack.py with my local official FWUP0021.DAT (v2.00) and fujimod templates to generate Rescue v2 files under build/recovery-card, then explain manual copy and hold DISP/BACK + ON recovery steps.
```

### 4. Adapt / Customize Menu Strings for Your Camera Language

```text
Using my local Xp3-EROS checkout, my X-Pro3 UI language is set to <YOUR LANGUAGE, e.g. English / Japanese / Traditional Chinese>.
Please inspect the language fallback logic and UTF-16LE string tables in tools/xp3_build.py (LEAK_TEXT_EN_BASE, BEAUTY_DESC_EN_BASE, desc_en, and examples/looks_template.json) and adapt the menu text for my language:
1. Strictly preserve every fixed byte-length slot limit and camera font-pack compatibility (pure ASCII English is guaranteed glitch-free across all language packs; verify native glyph coverage before using non-ASCII scripts);
2. Rebuild build/sd locally and run tests/verify_unicorn.py (confirming Test #21 multi-language & FONT_BIG5.FDL isolation passes).
```

---

## Key Features (Build #46 · 10 Modules)

- **1. 7 Original 12-bit 3D LUTs & Trademark-Free Sub-LCD Boxes**: Natively integrated across Live View, I.Q. / Fn / Q menus, JPEG capture, and in-camera RAW conversion, with bilingual descriptions, custom EXIF tags, trademark-free `176×176` 4bpp Sub-LCD art, isolation from Movie/BKT and `$BACKUP`, plus `--extra-luts-json` custom `.cube` mounting.
- **2. Independent 5-Aspect Expansion (`3:2` / `16:9` / `1:1` / `4:3` / `65:24`)**: Preserves native `16:9`, unlocks `4:3 (23M)`, and adds `65:24 (14M)` panoramic framing; synchronized EVF / LCD / OVF BrightFrame / ERF guides, calibrated 4:3 AF boxes, and JPEG crops protected by pure-RAM shadow locks (zero NVRAM pollution).
- **3. Physical Red Halation v3 + 4-Mode I.Q. Switch (Build #41)**: 16-bit linear TIR/DIR highlight red bloom without yellow cast, controlled via **`HALATION` (`AUTO / OFF / WEAK / STRONG`)** in `I.Q.` — `AUTO` enables standard halation on `EROS T800` / `SOLAR 800` (Slot 1/2); `WEAK` / `STRONG` apply across all stock and custom films, automatically skipping in-camera RAW conversion.
- **4. Zero-Grid Infinite-Period Silver Grain (Builds #42–#46, Upgraded)**: Inspired by the physical density model of [`spektrafilm`](https://github.com/andreavolpato/spektrafilm), perturbs negative **optical density (`D_neg`)** and remaps through a smooth **H&D print S-curve** with **zero hard luminance thresholds or boundary seams**. Build #46 replaces repeating tiles and `2×2` block copies with **stateless dual-angle rotated Smoothstep Gaussian lattices (`2.35 px / +23°` + `1.35 px / -37°`) + per-pixel `1 px` Gaussian hash** (**infinite period, `odd/even ≈ 1.00×`, `max|AC| < 0.02`**). Controlled via **`SILVER GRAIN` (`OFF / FINE / CINE / COARSE / PUSH`)** in `I.Q.`, **automatically disabling stock Grain Effect (and guarding recipe recalls) while active, and restoring it when set back to `OFF`**. Runs after halation/light leak and before date stamp.
- **5. 35mm Photochemical Light Leak**: 6 physical morphologies × 4 optical palettes with plain-language bilingual I.Q. menus, deterministic per-shot seeding across preview and main JPEGs, automatic aspect-mask clipping, and `.RAF` left untouched.
- **6. 7 Optical Date & Film Stamps**: 7 trademark-free data-back styles, auto-adapting to horizontal/vertical orientation, aspect ratios, and the full 20-entry film-name table.
- **7. Portrait Beauty, Face-Box Slim & CCD Slim**: 4 pure-RAM offline modes (`SKIN SOFT` / `SKIN GLOW` / `FACE SLIM` / `CCD SLIM`) using transient face rectangles only — zero biometrics extracted, stored, or sent.
- **8. Optional Slot-Linked IQ Recipes (Default OFF)**: Leaves stock parameters untouched unless opted in via `--recipe-mode 1|2` or `XP3RCP.BIN` (12-way WB Shift auto-recall with full `C1..C7` isolation).
- **9. Lower Power Drain & Higher Efficiency (34× Faster Guard)**: Steady-state LUT integrity self-healing reduced from ~`49,000` to **`1,431` ARM instructions (34× faster)**; default lean builds perform **0 background SD write I/O** to eliminate log-write battery drain, plus anti-spin-trap hardening on boot and playback paths.
- **10. Multi-Language Architecture & 23-Test Regression Suite (Hardware Testing Scope)**: **All physical on-camera hardware development and testing were conducted on Simplified Chinese UI (`FONT_GB.FDL`)**. Non-Simplified-Chinese UI languages (English / LATIN, Traditional Chinese / BIG5, Japanese / JIS, etc.) automatically fall back to pure-ASCII English strings, clear `FONT_BIG5.FDL` RAM with build-time zero-overlap assertions, and pass **Unicorn ARM + MMU Tests #21–#23**, but **have not yet been individually verified on physical cameras set to those UI languages**. Users on other languages can use the automatic ASCII English fallback or follow Prompt #4 above to customize menu strings during local build and verify via `verify_unicorn.py`.

---

## Original 7 Trademark-Free Looks & Sub-LCD Boxes

Ships with **7 analytical `16³` 3D LUTs and `176×176` 4bpp Sub-LCD film boxes** (zero third-party `.cube` files, zero third-party trademarks):

`EROS T800`, `SOLAR 800`, `TOKYO 88`, `SKIN 400`, `SLIDE 64`, `EROS MONO`, `CHROMA+`.

![Xp3 EROS 7 original trademark-free Sub-LCD film boxes](assets/previews/eros_7_filmboxes_preview.jpg)

Copy [examples/looks_template.json](examples/looks_template.json) to mount your own `.cube` presets via `--extra-luts-json` (never commit private/commercial `.cube` files).

#### Optional: External Open-Source Physical Film LUTs (Zero Redistribution)

Run an independent open-source physical film simulator **outside** this repository (such as [`spektrafilm`](https://github.com/andreavolpato/spektrafilm)) to export `16³` or `33³` `.cube` files (auto-resampled to `16³` 12-bit), place them under gitignored `inputs/luts/`, and pass `--extra-luts-json`.

> **License Note:** External simulators such as `spektrafilm` may use licenses (e.g., `GPL-3.0`) incompatible with `GPL-2.0-only`. Nothing from those projects is bundled or redistributed here — local builds remain strictly for personal non-commercial use.

---

## Feature Showcase (Real Camera Outputs & Synthetic Verification)

#### 1. Independent 5-Aspect Expansion (`4:3` & `65:24`) & Viewfinder Sync
![Xp3 EROS 5-aspect expansion and viewfinder sync preview](assets/previews/aspect_modes_preview.jpg)

#### 2. Physical Red Halation v3 (Real In-Camera Highlight Diffusion)
![Xp3 EROS physical red halation preview](assets/previews/halation_preview.jpg)

#### 3. 35mm Photochemical Light Leak (Real Outputs + 6 Engine Morphologies)
![Xp3 EROS 35mm light leak preview](assets/previews/light_leak_preview.jpg)

#### 4. Optical Date & Film Stamp (Hardware-Rendered Proof)
![Xp3 EROS optical date and film stamp proof](assets/previews/date_stamp_preview.jpg)

#### 5. Portrait Beauty, Face-Box Slim & CCD Slim (Synthetic Grid Proof, Zero Real Faces)
![Xp3 EROS portrait beauty and slim Build 40 verification](assets/previews/beauty_slim_preview.jpg)

---

## Local Build & Verification

**Prerequisites:** X-Pro3 official firmware **`v2.00`**, `inputs/FWUP0021.DAT` (SHA-256: `30ca22af2e1341c65d8f0637cc5e3ec675628cee8f517de0f1275bb5725c9f39`), external [`fujimod`](assets/loader/fujimod/README.md) templates, Python 3.10+ (`numpy`, `pillow`, `keystone-engine`, `unicorn`, `capstone`), and `zig`.

```sh
python tools/xp3_build.py \
  --dat inputs/FWUP0021.DAT \
  --fujimod-dir /path/to/fujimod/crates/recovery/assets \
  --out-dir build/sd
```

Optional flags: `--recipe-mode {0,1,2}` (default `0`), `--extra-luts-json my_looks.json`, `--enable-sd-log` (default off), `--boot-mode {fast,rom}` (default `fast`).

Format a dedicated SD card as **MBR + FAT32 (32 KB cluster, NEVER exFAT / GPT; full-capacity 64 GB MBR + FAT32 is hardware-verified)**, copy `FFINIT.BIN` and `FFBOOT.BIN` to the root, verify read-back `SHA256SUMS`, and cold-boot per [SAFETY.md](SAFETY.md): **`OFF` → insert SD → pull & re-insert battery → hold top `Fn1` + press `Rear Command Dial` inward → flip `ON` & release (`~0.05s` green LED)**.

```sh
python tests/repo_clean_check.py
python tests/verify_unicorn.py --build-dir build/sd
python tools/recipe_io.py test --out-dir build/sd
```

---

## Documentation Index

- **Legal & Disclaimers:** [LEGAL.zh-CN.md](LEGAL.zh-CN.md) | [English (LEGAL.md)](LEGAL.md)
- **Safety & Recovery:** [SAFETY.zh-CN.md](SAFETY.zh-CN.md) | [English (SAFETY.md)](SAFETY.md)
- **Third-Party Notices & Licenses:** [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) | [`LICENSES/`](LICENSES/) | [LICENSE](LICENSE) (`GPL-2.0-only`)
