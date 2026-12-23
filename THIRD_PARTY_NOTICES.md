# Third-Party Notices & Attribution (Xp3 EROS)

This repository (**Xp3 EROS**, source slug `xp3-cfw`) distributes **open-source build tools, clean-room C/ARM sources, and documentation only**. It does not bundle proprietary Fujifilm firmware files, decryption keys, icons, fonts, or third-party commercial `.cube` presets.

This project builds on and acknowledges the following open-source projects and assets:

---

## 1. fujimod (GPL-2.0-only)

- **Upstream:** `https://github.com/justjake/fujimod` (verified against commit `b8056a2d`)
- **License:** GNU General Public License v2.0 only (`LICENSE`, `assets/loader/fujimod/LICENSE`)
- **Scope used:**
  - Declarative X-Processor 4 recovery recipe (`assets/loader/xpro3-200-recipe.json`) and green-LED GPIO proof catalog (`assets/loader/xpro3-200-green-led.json`).
  - Symbol/fixup layout descriptors (`sd-boot-v1-xp4-loader.generated.json`, `sd-boot-v1-xp4-sd-card-fast-read.generated.json`); unused upstream Rust sources are not duplicated here.
- **GPL-2.0 Section 3 Compliance Note:** Upstream precompiled loader templates (`sd-boot-v1-xp4-loader.generated.bin` and `sd-boot-v1-xp4-sd-card-fast-read.generated.bin`) do not have checked-in ARM assembly/C Corresponding Source in upstream `fujimod` and are therefore **not** redistributed inside this repository. Builders supply them locally from their own checkout via `--fujimod-dir` (see `assets/loader/fujimod/README.md`). The early green-LED initializer is implemented cleanly from scratch in GPL-2.0 ARM assembly (`assets/loader/early_led_arm.S`) and assembled at build time.

---

## 2. xt3-cfw (MIT License)

- **Upstream:** `https://github.com/johnborillo/xt3-cfw`
- **Scope used:**
  - Fast SD card CMD18 + SDMA read architecture referenced by upstream `fujimod`'s fast-read loader template.
  - Single-contour zero-width cut hole-splicing technique (`_map_letter_one_contour` in `tools/gvff_codec.py`) for X-Processor 4 OpenVG menu badge rendering.
- **License Notice:**

```text
MIT License

Copyright (c) 2026 the xt3-cfw contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## 3. gfx100s-fireware (GPL-2.0-only)

- **Upstream:** `https://github.com/jiutianzuowu/gfx100s-fireware` (verified against commit `f856968`; `packed_stage.S` introduced in commit `b9532fbaedabb96496368830ab0f5817eb1242ba`)
- **License:** GNU General Public License v2.0 only (`assets/loader/gfx100s-fireware/LICENSE`)
- **Scope used:**
  - Verbatim ARM packed-stage zero-page unpacker Corresponding Source (`assets/loader/gfx100s-fireware/packed_stage.S`), reproducible 256-byte binary (`packed-stage.bin`), layout offsets (`packed-stage.json`), and build instructions (`assets/loader/gfx100s-fireware/README.md`).

---

## 4. Lato Font (`Lato-Bold.ttf`) (SIL Open Font License 1.1)

- **Asset:** `assets/fonts/Lato-Bold.ttf`
- **License:** SIL Open Font License 1.1 (`assets/fonts/OFL.txt`)
- **Scope used:** Open-source typeface for cross-platform 176x176 4bpp Sub-LCD film-box rendering in `tools/sublcd_filmbox.py`.

---

## 5. OpenVG 1.1 / GVFF Format Reference (`tools/gvff_codec.py`)

`tools/gvff_codec.py` is a clean-room Python parser, encoder, and geometric polygon glyph synthesizer written for interoperability with the Khronos OpenVG 1.1 path command specification and Fujifilm's GVFF binary container structure (56-byte header, 36-byte paint entries, aligned path command bytes, and little-endian IEEE-754 float coordinate streams). It incorporates the MIT-licensed `xt3-cfw` single-contour hole-splicing method and contains zero code copied from unlicensed repositories and zero extracted proprietary glyphs.

---

## 6. License Templates & `MITNC-1.0` Provenance (`LICENSES/`)

- **`MITNC-1.0` (`LicenseRef-MITNC-1.0`):** `LICENSES/MITNC-1.0.txt` follows the verbatim text of the MIT + NO CLAUDE License (`https://github.com/the-shop/mitnc`), with the copyright holder line set to `xp3-cfw contributors`. Applied strictly to original standalone `src/` kernels and pure-Python tools (never to upstream `GPL-2.0-only` code or combined firmware builds; see `LEGAL.md`).
- **Standard Open-Source & Non-Commercial Reference Texts:** Verbatim SPDX texts for `PolyForm-Noncommercial-1.0.0` (`LICENSES/PolyForm-Noncommercial-1.0.0.txt`), `GPL-2.0-only` (`LICENSES/GPL-2.0-only.txt`), `MIT` (`LICENSES/MIT.txt`), `Apache-2.0` (`LICENSES/Apache-2.0.txt`), and `BSD-3-Clause` (`LICENSES/BSD-3-Clause.txt`) are included for reference and compliance.
