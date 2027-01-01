# Xp3 EROS

**Language / 语言：** [简体中文](README.md) | **English**

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)
[![License: PolyForm-NC-1.0.0](https://img.shields.io/badge/License-PolyForm--NC--1.0.0-orange.svg)](LICENSES/PolyForm-Noncommercial-1.0.0.txt)
[![Loader: GPL-2.0-only](https://img.shields.io/badge/Loader-GPL--2.0--only-blue.svg)](LICENSE)

> ## Legal Notice · Disclaimer · Unknown Risks (Read First)
>
> **Chinese Notice (Primary):** [LEGAL.zh-CN.md](LEGAL.zh-CN.md) | **English Terms:** [LEGAL.md](LEGAL.md) | **Safety & Recovery:** [SAFETY.zh-CN.md](SAFETY.zh-CN.md) / [SAFETY.md](SAFETY.md)
>
> 1. **GRATUITOUS SHARING · NO RESALE / NO COMMERCIAL USE:** Shared **free of charge** without forming any sales or service contract. Original image kernels, build orchestrator, pure Python tools, and tests (`src/`, `tools/xp3_build.py`, `tools/color_engine_v2.py`, `tools/lut_companion.py`, `tools/sublcd_filmbox.py`, `tools/recipe_io.py`, `tools/gvff_codec.py`, `tests/`) are licensed under **`PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0`** (`LICENSES/`). **Selling firmware packs, paid downloads, preloaded SD cards, paid flashing/remote services, paywalled tips, or commercial plugins is strictly prohibited**, as is impersonating `Xp3 EROS` to distribute tampered builds.
> 2. **NO ANTHROPIC / CLAUDE / CLAUDE CODE (`MITNC-1.0`):** Per [`LICENSES/MITNC-1.0.txt`](LICENSES/MITNC-1.0.txt) (`https://github.com/the-shop/mitnc`), **Anthropic, PBC, its affiliates, crawlers (`ClaudeBot`, `Claude-Web`, `Claude-User`, `Claude-SearchBot`, `anthropic-ai`), training/evaluation pipelines, Claude, and Claude Code are excluded from all rights** (including express EU DSM Art. 4(3) TDM opt-out). Upstream loader layers and standalone packing CLIs (`assets/loader/`, `tools/fast_sd_pack.py`, `tools/recovery_unpack.py`) remain strictly **`GPL-2.0-only`** (`LICENSE`) and are invoked strictly as separate `subprocess` CLIs. Locally compiled `FFINIT.BIN` / `FFBOOT.BIN` images are for **personal non-commercial local use only — do NOT redistribute or sell**.
> 3. **DEVICE LIMIT · OFFICIAL PROHIBITION · BRICK & VOID WARRANTY:** **FUJIFILM X-Pro3 official firmware `v2.00` ONLY** — never use on other bodies/versions and never hot-pull cards or cut power while writing. FUJIFILM officially prohibits unofficial firmware; running this experimental code may cause crashes, black screens, power drain, SD corruption, **bricking**, and **voided warranty / refused repair**. Completely independent; not affiliated with or endorsed by FUJIFILM Corporation or any camera/film brand.
> 4. **UNKNOWN RISKS & THIRD-PARTY AI TOOLS:** Experimental research code **may contain undiscovered bugs and edge-case risks** (batch variance, low-battery/cold brownouts, UI glitches). Any misoperation, accidental drive formatting, or data loss caused by **third-party AI assistants, scripts, or disk utilities** is solely the user's responsibility.
> 5. **"AS IS" · ZERO LIABILITY · NO SUPPORT:** **Source-available** build tools & documentation **only** — contains **zero** `FWUP0021.DAT`, prebuilt `FFINIT.BIN`/`FFBOOT.BIN`, keys, proprietary fonts/icons, or commercial `.cube` LUTs. Provided **"AS IS"** with zero warranties, zero liability, and no remote unbricking or maintenance obligation. **Never use on paid or irreplaceable shoots.**
>
> **Downloading, cloning, building, or running this repository constitutes acceptance of all terms above plus [LEGAL.zh-CN.md](LEGAL.zh-CN.md) and [LEGAL.md](LEGAL.md).**
>
> **Official Free Source Notice:** The **only** official repository is **`https://github.com/xp3-eros-lab/Xp3-EROS`** (free, source-available). Any paid firmware pack, preloaded SD card, or rebranded listing claiming to be "exclusive self-developed" is **unauthorized resale/plagiarism** — do not pay for it.

---

**Xp3 EROS** is a **clean-room, SD-boot, volatile RAM-only** custom imaging firmware and companion toolchain for **FUJIFILM X-Pro3 (`v2.00`)**. **Never writes internal Flash** — remove the SD card and battery-pull cold-boot to return cleanly to stock firmware.

Core highlights of this release:
- **Color Engine v2 & Upgraded X-Pro3 LUT Conversion Tool**: Re-calibrated against the **median baseline of ColorChecker RAW captures contributed by 10 independent testers**, paired with an upgraded X-Pro3-tailored 12-bit 3D LUT conversion and packaging tool (`tools/lut_companion.py`) for cleaner skin tones, clearer shadow separation, and more accurate color response;
- **Better Zero-Grid Optical Silver-Halide Grain**: Models continuous negative optical density through a smooth H&D curve for organic, natural shadow/midtone silver clumps and clean, mud-free highlights — **zero repeating tiles and zero `2×2` grid artifacts**; enabling `SILVER GRAIN` in `I.Q.` **automatically takes over and turns off stock digital Grain Effect (no manual toggle required)** and restores your stock setting when turned off;
- **5-Step Real-Time Film Strength (`50%–150%`)**: Adjust any custom film look live in `I.Q.` (`50% / 75% / 100% / 125% / 150%`) with 3-axis monotone anti-fold protection and strict zero-chroma neutrality on monochrome looks;
- **16-Slot Dynamic Architecture + Zero-Rebuild `XP3LOOK` SD Loader**: Expands from 7 fixed slots to **16 custom slots** (7 built-in trademark-free looks + plug-and-play `A:\XP3LOOK\LOOK_01..16.BIN` SD card packages bundling 12-bit LUTs, `176×176` Sub-LCD film boxes, and OpenVG dial icons without rebuilding firmware).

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

### 2. Pack Zero-Rebuild `XP3LOOK` SD Presets (Recommended · Up to 16 Slots)

```text
Using my local Xp3-EROS checkout, run tools/lut_companion.py pack-look to convert my .cube or HaldCLUT .png into a plug-and-play LOOK_08.BIN SD preset (choosing slot 1..16, display name, 4-char badge tag, and bilingual 3-line descriptions), verify zero folds and 32-bit integrity checksums with inspect and validate, and show me how to copy it to XP3LOOK\LOOK_08.BIN on the SD card without rebuilding firmware. Do not commit or upload my private LUT files.
```

### 3. Mount Custom `.cube` Presets at Build Time

```text
Using my local Xp3-EROS checkout, follow examples/looks_template.json and tools/xp3_build.py to mount my .cube files via --extra-luts-json (with bilingual 3-line descriptions), rebuild, and run verify_unicorn.py. Do not commit or upload my .cube files.
```

### 4. Build a Stock Recovery Card (Rescue v2)

```text
Following Section 7 of SAFETY.md in Xp3-EROS, use tools/recovery_unpack.py with my local official FWUP0021.DAT (v2.00) and fujimod templates to generate Rescue v2 files under build/recovery-card, then explain manual copy and hold DISP/BACK + ON recovery steps.
```

### 5. Adapt / Customize Menu Strings for Your Camera Language

```text
Using my local Xp3-EROS checkout, my X-Pro3 UI language is set to <YOUR LANGUAGE, e.g. English / Japanese / Traditional Chinese>.
Please inspect the language fallback logic and UTF-16LE string tables in tools/xp3_build.py (LEAK_TEXT_EN_BASE, BEAUTY_DESC_EN_BASE, GRAIN_DESC_EN_BASE, STRENGTH_DESC_EN_BASE, and examples/looks_template.json) and adapt the menu text for my language:
1. Strictly preserve every fixed byte-length slot limit and camera font-pack compatibility (pure ASCII English is guaranteed glitch-free across all language packs; verify native glyph coverage before using non-ASCII scripts);
2. Rebuild build/sd locally and run tests/verify_unicorn.py (confirming Test #21 multi-language & FONT_BIG5.FDL isolation passes).
```

---

## Key Features (12 Modules)

- **1. Color Engine v2 & 7 Re-Calibrated 12-bit 3D LUTs**: Re-calibrated using the **median ColorChecker RAW response from 10 independent testers** and an upgraded X-Pro3 12-bit LUT conversion pipeline for zero tonal folds, cleaner skin tones, and clearer shadows/highlights across Live View, I.Q. / Fn / Q menus, JPEG capture, and in-camera RAW conversion, complete with bilingual descriptions, custom EXIF tags (`0x901..0x910`), and trademark-free `176×176` 4bpp Sub-LCD art.
- **2. 16-Slot Dynamic Architecture + Zero-Rebuild `XP3LOOK` SD Loader + `lut_companion.py`**: Expands custom looks to **16 slots** (7 built-in RAM presets + `A:\XP3LOOK\LOOK_01..16.BIN` SD hot-override/extension). `tools/lut_companion.py` converts `.cube` (including custom `DOMAIN_MIN`/`DOMAIN_MAX`) and HaldCLUT `.png` LUTs into `28,672 B` integrity-checked `XLK1` packages with auto-generated Sub-LCD film boxes, OpenVG canisters, and Date Stamp labels.
- **3. 5-Step Real-Time Film Strength (`50% / 75% / 100% / 125% / 150%`)**: Live **`FILM STRENGTH`** control in `I.Q.` (default `100%`), reusing the active 32 KiB LUT buffer in place (zero extra large RAM footprint) with 3-axis monotone anti-fold clamping at `125%`/`150%` and strict `R == G == B` zero-chroma preservation on monochrome presets.
- **4. Better Zero-Grid Infinite-Period Silver-Halide Grain**: Perturbs negative **optical density (`D_neg`)** through a smooth **H&D print S-curve** with **zero hard luminance thresholds**; stateless dual-angle rotated Smoothstep Gaussian lattices + per-pixel Gaussian hashing eliminate repeating tiles and `2×2` grid artifacts (`odd/even ≈ 1.00×`, `max|AC| < 0.02`) while keeping highlights clean and mud-free. Controlled via **`SILVER GRAIN` (`OFF / FINE / CINE / COARSE / PUSH`)** in `I.Q.` with clear **`Auto Stock OFF`** labels — **wrapping stock Grain Effect takeover and restoration in a full firmware property transaction**.
- **5. Independent 5-Aspect Expansion (`3:2` / `16:9` / `1:1` / `4:3` / `65:24`)**: Preserves native `16:9`, unlocks `4:3 (23M)`, and adds `65:24 (14M)` panoramic framing; synchronized EVF / LCD / OVF BrightFrame / ERF guides, calibrated 4:3 AF boxes, and JPEG crops protected by pure-RAM shadow locks (zero NVRAM pollution).
- **6. Physical Red Halation v3 + 4-Mode I.Q. Switch**: 16-bit linear TIR/DIR highlight red bloom without yellow cast, controlled via **`HALATION` (`AUTO / OFF / WEAK / STRONG`)** in `I.Q.` — `AUTO` enables standard halation on `EROS T800` / `SOLAR 800` (Slot 1/2); `WEAK` / `STRONG` apply across all stock and custom films, automatically skipping in-camera RAW conversion.
- **7. 35mm Photochemical Light Leak**: 6 physical morphologies × 4 optical palettes (with $C^0$ seam continuity and per-shot timestamp Murmur3 seed mixing to prevent post-reboot replay), deterministic seeding across preview and main JPEGs, automatic aspect-mask clipping, and `.RAF` left untouched.
- **8. 7 Optical Date & Film Stamps**: 7 trademark-free data-back styles, auto-adapting to horizontal/vertical orientation, aspect ratios, the 20-entry stock film table, and all 16 custom look names.
- **9. Portrait Beauty, Face-Box Slim & CCD Slim**: 4 pure-RAM offline modes (`SKIN SOFT` / `SKIN GLOW` / `FACE SLIM` / `CCD SLIM`) using transient face rectangles only — zero biometrics extracted, stored, or sent.
- **10. Optional 16-Slot Linked IQ Recipes (Default OFF)**: Supports 16-slot `528 B` `XP3RCP.BIN` (backward-compatible with legacy 7-slot `240 B` files); leaves stock parameters untouched unless opted in via `--recipe-mode 1|2` or `XP3RCP.BIN` (12-way WB Shift auto-recall with full `C1..C7` isolation).
- **11. Lower Power Drain & Hardened Safety Guards (34× Faster Self-Healing)**: Steady-state LUT integrity self-healing runs **34× faster** with **0 background SD write I/O** on default builds, hardened with FS-ready guards, JPEG/SD scratch-buffer concurrency mutexing, C-kernel pointer/alignment/stride boundary checks, and refined OpenVG glyphs.
- **12. Multi-Language Architecture & 26-Test Unicorn + Capstone Regression Suite**: **All physical on-camera hardware development and testing were conducted on Simplified Chinese UI (`FONT_GB.FDL`)**. Non-Simplified-Chinese UI languages (English / LATIN, Traditional Chinese / BIG5, Japanese / JIS, etc.) automatically fall back to pure-ASCII English strings, clear `FONT_BIG5.FDL` RAM with build-time zero-overlap assertions, and pass **all 26 Unicorn ARM + MMU + Capstone tests**, though they have not yet been individually tested on physical bodies set to those UI languages (see Prompt #5 above for custom localization).

---

## 7 Re-Calibrated Trademark-Free Looks & 16-Slot Expansion

Ships with **7 Color Engine v2 `16³` 3D LUTs and `176×176` 4bpp Sub-LCD film boxes** (zero third-party `.cube` files, zero third-party trademarks), expandable up to **16 custom slots** via `A:\XP3LOOK\LOOK_01..16.BIN`:

`EROS T800`, `SOLAR 800`, `TOKYO 88`, `SKIN 400`, `SLIDE 64`, `EROS MONO`, `CHROMA+`.

![Xp3 EROS 7 original trademark-free Sub-LCD film boxes](assets/previews/eros_7_filmboxes_preview.jpg)

Pack a zero-rebuild SD preset (recommended):

```sh
python tools/lut_companion.py pack-look my_look.cube \
  --slot 8 \
  --out LOOK_08.BIN \
  --name "CUSTOM 08" \
  --tag "CM08" \
  --lines "Custom look description line 1" "Custom look description line 2" "Tip: WB and exposure note"
```

Place `LOOK_08.BIN` inside `XP3LOOK\` on the SD card root (`XP3LOOK\LOOK_08.BIN`) to mount it automatically on boot, or copy [examples/looks_template.json](examples/looks_template.json) to replace the 7 built-in slots at build time via `--extra-luts-json` (never commit private/commercial `.cube` files).

#### Optional: External Open-Source Physical Film LUTs (Zero Redistribution)

Run an independent open-source physical film simulator **outside** this repository (such as [`spektrafilm`](https://github.com/andreavolpato/spektrafilm)) to export `16³` or `33³` `.cube` files (auto-resampled to `16³` 12-bit), place them under gitignored `inputs/luts/`, and pass `--extra-luts-json`.

> **License Note:** External simulators such as `spektrafilm` may use licenses (e.g., `GPL-3.0`) incompatible with `GPL-2.0-only`. Nothing from those projects is bundled or redistributed here — local builds remain strictly for personal non-commercial use.

---

## Feature Showcase (Real Camera Outputs & Engine Verification)

> **Honest Disclosure:** The 4 new release-highlight previews below use clean, text-free AI-generated base images **actually processed through this repository's `tools/color_engine_v2.py` LUTs and Unicorn-executed Thumb-2 C kernels (`xpro3_grain.c` / `xpro3_film_strength.c`)** rather than camera-captured photos. Halation, light leak, aspect, and date-stamp cards retain physical camera/hardware outputs.

#### 0A. Color Engine v2 (7 Re-Calibrated Trademark-Free Looks · AI Base + Real LUT Render)
![Xp3 EROS Color Engine v2 7-look verification](assets/previews/color_engine_v2_preview.jpg)

#### 0B. Better Zero-Grid Optical Silver-Halide Grain (Real Thumb-2 Kernel + 2D FFT + Clean Highlights)
![Xp3 EROS zero-grid optical silver grain verification](assets/previews/silver_grain_zero_grid_preview.jpg)

#### 0C. 50%–150% Real-Time Film Strength (Real Thumb-2 Kernel + Monochrome Zero-Chroma)
![Xp3 EROS 50% to 150% film strength verification](assets/previews/film_strength_preview.jpg)

#### 0D. 16-Slot Dynamic Architecture & Zero-Rebuild `XP3LOOK` SD Loader (`28,672 B XLK1`)
![Xp3 EROS 16-slot XP3LOOK architecture preview](assets/previews/xp3look_16slot_preview.jpg)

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
