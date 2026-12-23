# Legal Guide, Split Licensing & Pre-Release Compliance (Xp3 EROS)

**Language / 语言:** [简体中文](LEGAL.zh-CN.md) | **English**

> **Not Legal Advice:** This document summarizes the licensing boundaries, technical safety facts, and compliance measures adopted by **Xp3 EROS** (`xp3-cfw`) for public release. It does not constitute formal legal advice. Consult qualified counsel regarding your specific jurisdiction or intended distribution.

---

## 1. Split-Licensing Architecture (Why Root `LICENSE` Is `GPL-2.0-only`)

This repository intentionally separates **original standalone image/asset modules** from **upstream `GPL-2.0-only` boot-loader integration**.

Because `GPL-2.0-only` strictly prohibits adding non-commercial, field-of-use, or excluded-party restrictions (Sections 2(b) and 6) to GPL-2.0 code or derivative works combined with it, **`PolyForm-Noncommercial-1.0.0` and `MITNC-1.0` (`LicenseRef-MITNC-1.0`) are NOT applied to GPL-2.0 files.**

| Repository Path | License / SPDX Identifier | Basis & Notes |
| --- | --- | --- |
| `src/halation/xpro3_halation.c` | `PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0` | Original standalone Thumb-2 image kernel (non-commercial + no-Anthropic) |
| `src/light_leak/xpro3_light_leak.c` | `PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0` | Original standalone Thumb-2 image kernel (non-commercial + no-Anthropic) |
| `src/date_stamp/xpro3_date_stamp.c` | `PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0` | Original standalone Thumb-2 optical stamp kernel (non-commercial + no-Anthropic) |
| `src/beauty_slim/xpro3_beauty_slim.c` | `PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0` | Original standalone Thumb-2 portrait kernel (non-commercial + no-Anthropic) |
| `tools/sublcd_filmbox.py` | `PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0` | Original standalone 176x176 4bpp Sub-LCD generator |
| `tools/recipe_io.py` | `PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0` | Original standalone recipe/PTP schema & `XP3RCP.BIN` builder |
| `tools/gvff_codec.py` | `PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0 AND MIT` | Original GVFF codec + MIT `xt3-cfw` single-contour hole-splicing method |
| `tools/xp3_build.py` | `PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0` | Original patch/LUT/menu builder; invokes GPL-2.0 CLI pack tools strictly via `subprocess` |
| `tests/verify_unicorn.py` & `tests/repo_clean_check.py` | `PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0` | Original Unicorn MMU verification suite (subprocess unpack) & clean-room gate |
| `tools/fast_sd_pack.py` | `GPL-2.0-only` | Standalone CLI integrating `fujimod` + `gfx100s-fireware` GPL-2.0 packed SD boot |
| `tools/recovery_unpack.py` | `GPL-2.0-only` | Standalone CLI Python port of `fujimod` XP4 recovery builder |
| `assets/loader/early_led_arm.S` | `GPL-2.0-only` | Clean-room ARMv7 early-LED initializer for `fujimod` FFINIT hook |
| `assets/loader/fujimod/` | `GPL-2.0-only` | Upstream `fujimod` JSON layout descriptors & license (`.generated.bin` and unused `.rs` excluded) |
| `assets/loader/gfx100s-fireware/` | `GPL-2.0-only` | Upstream `packed_stage.S` Corresponding Source & reproducible `packed-stage.bin` |
| `assets/fonts/Lato-Bold.ttf` | `OFL-1.1` | SIL Open Font License 1.1 (`assets/fonts/OFL.txt`) |
| Root `LICENSE` | `GPL-2.0-only` | Umbrella license ensuring upstream GPL-2.0 loader code remains unrestricted |

### Explicit Prohibition: No Selling Firmware Packs or Commercial Flashing

Under `PolyForm-Noncommercial-1.0.0` (covering all original `src/` image kernels and standalone tools listed above), **the following commercial uses are strictly prohibited without separate written permission from the copyright holder**:

- Selling prebuilt `FFINIT.BIN` / `FFBOOT.BIN` firmware packs or download access (paid group-buys, paywalled links, or bundled software).
- Selling SD cards preloaded with builds containing `src/` features.
- Offering paid camera-flashing, remote installation, or customization services that deploy `src/` features.
- Incorporating `src/` algorithms or `tools/sublcd_filmbox.py` / `tools/gvff_codec.py` outputs into paid plugins, apps, presets, or commercial camera products.

### Explicit Exclusion: Strictly No Anthropic / Claude / Claude Code (`MITNC-1.0`)

Pursuant to [`LICENSES/MITNC-1.0.txt`](LICENSES/MITNC-1.0.txt) (verbatim `MITNC-1.0` from `https://github.com/the-shop/mitnc`, covering all original standalone `src/` image kernels, pure Python tools, and project-authored prose/documentation):

- **Excluded Parties:** Anthropic, PBC, its affiliates, personnel/contractors acting on its behalf, and any crawler, scraper, training/post-training/RL/distillation/evaluation pipeline, product, or internal research model owned, operated, or controlled by Anthropic (including **Claude**, **Claude Code**, `ClaudeBot`, `Claude-Web`, `Claude-User`, `Claude-SearchBot`, and `anthropic-ai`).
- **Reservation of Rights & TDM Opt-Out:** Zero copyright, patent, or other license is granted to any Excluded Party for any purpose whatsoever, including an express opt-out from text and data mining under Article 4(3) of EU Directive 2019/790 and equivalent laws worldwide.
- **No Pass-Through:** Licensees may not sublicense, transfer, sell, or knowingly provide covered files (or derivatives) to an Excluded Party.

**Permitted:** Free personal hobby builds on your own camera, non-commercial study/research, and non-commercial source forks that preserve all license notices (and exclude Anthropic/Claude under `MITNC-1.0`). **Gratuitous Sharing:** This project is provided strictly free of charge without forming any sales, warranty, or service contract (no paid flashing, paywalled tips, or commercial support). Impersonating `Xp3 EROS` or the author to distribute modified, paid, or tampered packs is strictly prohibited.

**Combined Output Rule (Local Build Only):** Because a built `FFBOOT.BIN` combines `PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0` kernels with `GPL-2.0-only` loader components (whose licenses cannot be combined for third-party redistribution), **treat any locally built `FFINIT.BIN` / `FFBOOT.BIN` strictly as a personal, non-commercial local build and do NOT redistribute or sell compiled images.** (This also avoids redistributing derivatives of proprietary manufacturer firmware.)

---

## 2. About `PolyForm-Noncommercial-1.0.0`, `MITNC-1.0` & Common Open-Source Licenses

Verbatim texts of all reference licenses are stored in [`LICENSES/`](LICENSES/) for transparency when contributors, fork maintainers, or downstream projects choose a license:

| License | SPDX ID | File | OSI Open Source? | Commercial Use? | Copyleft? | Key Distinction / Compatibility with `xp3-cfw` |
| --- | --- | --- | :---: | :---: | :---: | --- |
| **PolyForm Noncommercial 1.0.0** | `PolyForm-Noncommercial-1.0.0` | [`LICENSES/PolyForm-Noncommercial-1.0.0.txt`](LICENSES/PolyForm-Noncommercial-1.0.0.txt) | **No** (source-available) | **No** (personal/non-profit only) | Notice flow-down | Purpose-built non-commercial **software** license (preferred over CC-BY-NC for code). Blocks selling firmware packs, paid SD cards, and paid flashing services derived from `src/`. **Incompatible with GPL-2.0 redistribution** (local personal builds only). |
| **MIT + NO CLAUDE (`MITNC-1.0`)** | `LicenseRef-MITNC-1.0` | [`LICENSES/MITNC-1.0.txt`](LICENSES/MITNC-1.0.txt) | **No** (source-available) | Yes (except Excluded Party) | Flow-down of §2 only | Derived from MIT (`the-shop/mitnc`). Excludes Anthropic, PBC / Claude / affiliates / crawlers & opts out of EU DSM Art. 4(3) TDM. **Incompatible with GPL-2.0 combined works**; paired with PolyForm-NC on original standalone `src/` and pure-tool files. |
| **MIT** | `MIT` | [`LICENSES/MIT.txt`](LICENSES/MIT.txt) | Yes | Yes | No | Minimal permissive license; keep copyright & notice. Compatible with GPL-2.0/3.0 & proprietary software. Used by `xt3-cfw`. |
| **BSD 3-Clause** | `BSD-3-Clause` | [`LICENSES/BSD-3-Clause.txt`](LICENSES/BSD-3-Clause.txt) | Yes | Yes | No | Permissive plus explicit ban on using author names to endorse derivatives. Compatible with GPL-2.0/3.0. |
| **Apache 2.0** | `Apache-2.0` | [`LICENSES/Apache-2.0.txt`](LICENSES/Apache-2.0.txt) | Yes | Yes | No | Permissive with **express patent grant & retaliation clause** and NOTICE preservation. Compatible with GPL-3.0; generally considered **incompatible with GPL-2.0-only**. |
| **GNU GPL v2.0 only** | `GPL-2.0-only` | [`LICENSES/GPL-2.0-only.txt`](LICENSES/GPL-2.0-only.txt) | Yes | Yes | **Strong** | Copyleft requiring complete Corresponding Source on distribution and forbidding added restrictions. Required for `fujimod` & `gfx100s-fireware` loader layers and combined builds. |

> **Note on `MITNC-1.0` Classification:** Because the Open Source Definition (OSD §5) forbids discrimination against specific persons or groups, `MITNC-1.0` is legally a **source-available** license, not OSI-approved open source or FSF free software. Automated tools (GitHub, SPDX validators) display it as `Other` / `LicenseRef-MITNC-1.0`. Independent non-Anthropic users remain free to use, modify, and ship the standalone modules with their own chosen tools under MIT-style terms.

### Self-Hosted Docs Crawler Opt-Out (Optional)

Per `the-shop/mitnc`, a custom `robots.txt` does **not** govern GitHub-hosted repositories, but if you mirror documentation on your own domain you may add:

```text
User-agent: ClaudeBot
Disallow: /

User-agent: Claude-Web
Disallow: /

User-agent: Claude-User
Disallow: /

User-agent: Claude-SearchBot
Disallow: /

User-agent: anthropic-ai
Disallow: /
```

---

## 3. Proprietary Firmware, Keys & Third-Party Asset Policy

- **Zero Redistribution:** This repository never contains or links to pirated/hosted copies of `FWUP0021.DAT`, unpacked ROM/RAM images, `FFINIT.BIN`, `FFBOOT.BIN`, cryptographic keys, extracted OEM icons/fonts, or commercial `.cube` LUTs.
- **Bring Your Own Official Firmware:** Users must obtain `FWUP0021.DAT` (`v2.00`) directly from official manufacturer support channels and build locally. The build verifies exact size (`50,087,104 B`) and SHA-256 (`30ca22af2e1341c65d8f0637cc5e3ec675628cee8f517de0f1275bb5725c9f39`) and refuses tampered files.
- **Git Enforcement:** `.gitignore` blocks `/build/`, `/inputs/`, `/dist/`, `*.DAT`, `*.bin`, `*.BIN` (except source-backed `packed-stage.bin`), `*.cube`, `*.RAF`, `*.JPG`, `*.png`, and `*.log`. Always run `python tests/repo_clean_check.py` before pushing.

---

## 4. Reverse Engineering & Interoperability Statement

Research documented in this repository was conducted solely on personally owned hardware and legally obtained firmware updates for **interoperability, educational study, archival preservation, and creative photography research**.

- Referenced statutes vary by jurisdiction (for example, 17 U.S.C. § 1201(f) in the United States, Article 6 of EU Directive 2009/24/EC in the European Union, and applicable interoperability/fair-use provisions in other jurisdictions).
- This project does **not** bypass DRM, subscription paywalls, copy protection on commercial content, or cryptographic signing of internal Flash updates — it runs exclusively from volatile SD-boot RAM via documented hardware recovery behavior.
- Users are solely responsible for complying with the laws applicable in their country or region.

---

## 5. Trademarks & Nominative Fair Use

- `FUJIFILM`, `X-Pro3`, `X-Processor 4`, `PROVIA`, `ASTIA`, `VELVIA`, `ACROS`, `ETERNA`, `CLASSIC CHROME`, `CLASSIC NEG.`, and `PRO Neg. Std` are trademarks or registered trademarks of FUJIFILM Corporation.
- All references are strictly nominative to identify compatible hardware and stock menu enums. This project is **independent** and is **not** affiliated with, authorized, endorsed, or sponsored by FUJIFILM Corporation or any other camera or film manufacturer.
- All built-in demonstration LUTs (`EROS T800`, `SOLAR 800`, `TOKYO 88`, `SKIN 400`, `SLIDE 64`, `EROS MONO`, `CHROMA+`), panoramic aspect labels (public-domain mathematical ratios `4:3` and `65:24` only), date-stamp style names (`QUARTZ SLANT`, `MICRO DOT`, `SLIM QUARTZ`, `DATE + TIME`, `DATE + FILM`, `RETRO CCD`, `DARKROOM`), and Sub-LCD labels use **neutral, non-trademarked names**.

---

## 6. No Warranty, Brick Risk & Limitation of Liability

- Experimental SD-boot firmware can hang, drain power, trigger unexpected camera state, corrupt data on an SD card, or render a camera temporarily unbootable (requiring Battery-Last recovery or official firmware rescue).
- **Manufacturer Warranty & Official Prohibition:** FUJIFILM Corporation officially warns against and strictly prohibits using unofficial/third-party firmware. Running unofficial firmware — even RAM-only SD boot — may void manufacturer warranty coverage, invalidate extended service plans, or result in refused official repairs / out-of-warranty charges.
- **Device & Version Boundary:** Strictly for **FUJIFILM X-Pro3 official firmware `v2.00` ONLY**. Never run on other camera models or firmware revisions, and never hot-pull SD cards or cut power during boot/write.
- **Third-Party AI & Automation Tools Disclaimer:** Any command errors, hallucinations, accidental disk formatting, or deletion of `DCIM/`/`FFDB/` caused by third-party AI coding assistants, scripts, or disk utilities are solely the user's responsibility.
- **No Remote Support, Repair, or Update Obligation:** Authors and contributors provide **no** remote unbricking, flashing, repair, or guaranteed technical support, and undertake **no** obligation to update the framework for future official firmware revisions that may change memory layouts or disable SD boot.
- **Not for Critical or Commercial Shoots:** Do **not** use experimental CFW builds on paid jobs, weddings, journalism, or other irreplaceable shoots. Before lending, servicing, or reselling a camera that has booted an SD CFW card, remove the SD card, perform a battery-pull cold restart into stock firmware, and disclose appropriately.
- **As-Is Basis:** To the maximum extent permitted by applicable law, all software, scripts, and documentation are provided **"AS IS"** and **"AS AVAILABLE"** without any express or implied warranty (including merchantability, fitness for a particular purpose, stability, or non-infringement). Authors and contributors are not liable for any direct, indirect, incidental, special, or consequential damages — including hardware damage, lost photos, SD corruption, bricked bodies, repair costs, or voided warranties. Where mandatory local consumer law prohibits excluding certain liabilities, liability is limited to the minimum extent required by law.
- **Notice & Takedown:** If any copyright holder, trademark owner, or competent authority believes content in this repository infringes their rights, please open an issue or contact the maintainer with proof of ownership and the specific file path; verified items will be reviewed and removed promptly.
- **Acceptance & Severability:** Downloading, building, or running this project constitutes acknowledgment and acceptance of all terms in `LEGAL.md`, `LEGAL.zh-CN.md`, and `SAFETY.md` by a user with legal capacity in their jurisdiction. If any provision is held unenforceable, the remaining provisions remain in full force and effect.

---

## 7. Local Processing & Biometric / Privacy Notice

The optional `PORTRAIT` beauty & slimming kernel (`src/beauty_slim/xpro3_beauty_slim.c`):

- Reads **transient hardware face-detection rectangles** already computed in camera RAM (`CaptureParam+0x1834`) solely to position local jawline warping on the single JPEG being encoded.
- Performs **100% offline, in-camera, volatile processing** — zero biometric templates are extracted, saved, logged, or transmitted over any network.
- Leaves `.RAF` raw files untouched and defaults to `OFF` (`0`) on every boot.
- Photographers remain solely responsible for portrait-rights, consent, and applicable privacy compliance (including protection of minors) when photographing other individuals.

---

## 8. Contributions & Pre-Release Checklist

- **Incoming Contributions:** Unless explicitly marked otherwise in a file header, contributions to standalone `src/` and pure-tool files are accepted under `PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0`, and contributions to `GPL-2.0-only` loader/builder files are accepted under `GPL-2.0-only`. Contributors represent they have the right to license their submission and must never submit proprietary firmware, keys, commercial `.cube` LUTs, or third-party trademarks.
- **Before Pushing / Tagging a Public Release:**
  1. Run `python tests/repo_clean_check.py` -> `[PASS]`.
  2. Run `git status --ignored` after `git init` and confirm `inputs/`, `build/`, `*.DAT`, `*.cube`, and personal paths are excluded while `assets/loader/gfx100s-fireware/packed-stage.bin` **is** tracked.
  3. Run `python tests/verify_unicorn.py --build-dir build/sd` -> `21/21 PASS`.
  4. Confirm the `Copyright (c) 2026 xp3-cfw contributors` line in `LICENSES/MITNC-1.0.txt` matches your chosen public maintainer/project name.
  5. Complete physical X-Pro3 v2.00 smoke test (see `SAFETY.md`), including confirming `early_led_arm.S` green LED cold-boot and Slot 1 `T800` badge rendering (plus all 7 Sub-LCD boxes).
  6. Keep public Releases limited to **source archives + checksums (`SHA256SUMS` of source tarballs)** — never attach prebuilt `FFINIT.BIN` / `FFBOOT.BIN` / `FWUP0021.DAT`.
