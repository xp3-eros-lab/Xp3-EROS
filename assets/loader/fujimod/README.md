# FujiMod XP4 Loader Assets (External Supply for GPL-2.0 Compliance)

This directory retains FujiMod's GPL-2.0-only license (`LICENSE`) and the JSON
symbol/fixup descriptors for the XP4 SD-boot templates:

- `sd-boot-v1-xp4-loader.generated.json`
- `sd-boot-v1-xp4-sd-card-fast-read.generated.json`

## Why `.generated.bin` Files Are Not Bundled Here

Upstream `justjake/fujimod` (`GPL-2.0-only`) ships precompiled binary loader
templates (`sd-boot-v1-xp4-loader.generated.bin` and
`sd-boot-v1-xp4-sd-card-fast-read.generated.bin`) in `crates/recovery/assets/`
without checked-in ARM assembly/C Corresponding Source. To strictly uphold
GPL-2.0 Section 3 (Corresponding Source), `xp3-cfw` does **not** redistribute
those precompiled binaries inside this repository.

Note that the early green-LED initializer is **built from clean-room GPL-2.0
ARM assembly source** in `assets/loader/early_led_arm.S` at build time and
requires no precompiled binary.

## How to Supply the Upstream FujiMod Templates Locally

1. Clone or download `justjake/fujimod` (verified against commit `b8056a2d`):
   ```sh
   git clone https://github.com/justjake/fujimod.git
   ```
2. Either pass `--fujimod-dir <path/to/fujimod/crates/recovery/assets>` (or
   `<path/to/fujimod>`) to `tools/xp3_build.py` / `tools/fast_sd_pack.py` /
   `tools/recovery_unpack.py`, set the environment variable `XP3_FUJIMOD_DIR`,
   or copy the two `.generated.bin` files into the gitignored local directory
   `inputs/fujimod/`:
   - `sd-boot-v1-xp4-loader.generated.bin`
     - Size: `2,572` bytes
     - SHA-256: `23f7d63ce004af625c3923b4bef5b1df356e08bb594743ba6a53cc0bc5fe1e36`
   - `sd-boot-v1-xp4-sd-card-fast-read.generated.bin`
     - Size: `5,176` bytes
     - SHA-256: `c2dc087045808e9c91c3e285550c1d99be07924d8c901d3b84b7e008d2e7bafd`

Both files are strictly SHA-256 verified by `tools/fast_sd_pack.py` and
`tools/recovery_unpack.py` before building `FFINIT.BIN`.
