# Safety Guide (Xp3 EROS)

**Language / 语言:** [简体中文](SAFETY.zh-CN.md) | **English**

Read this document carefully before building or inserting any SD card produced by this project into a camera.

> **Open-Source Build Tools & Documentation Only:** This repository distributes source code, build scripts, and technical documentation **only**. It does **not** distribute prebuilt firmware binaries (`FFINIT.BIN`, `FFBOOT.BIN`) or official Fujifilm firmware (`FWUP0021.DAT`). **Selling firmware packs, preloaded SD cards, or paid flashing services is strictly prohibited** (see [LEGAL.md](LEGAL.md) and [LEGAL.zh-CN.md](LEGAL.zh-CN.md)). FUJIFILM officially prohibits unofficial firmware, which carries brick and voided-warranty risk; you assume full responsibility for running SD-boot software on your own hardware.

---

## 1. Strictly SD-Boot RAM-Only (Zero Internal Flash Writes)

- All CFW images execute exclusively from volatile DRAM loaded from the SD card at cold boot.
- This project **never** modifies `FWUP0021.DAT`, never writes to internal NOR/NAND Flash, and never modifies read-only (`R-X` / `R--`) firmware segments at runtime.
- Removing the SD card and performing a cold restart (battery pull) immediately restores untouched factory firmware.

## 2. Official Firmware v2.00 Verification

- Builds strictly require official X-Pro3 firmware **v2.00** (`FWUP0021.DAT`, exact SHA-256 `30ca22af2e1341c65d8f0637cc5e3ec675628cee8f517de0f1275bb5725c9f39`).
- Any mismatched size, version, or checksum causes the builder to abort immediately.

## 3. SD Card Formatting Requirement: **MBR + FAT32 ONLY (32 KB Cluster), NO exFAT / GPT**

- **CRITICAL:** The X-Processor 4 Topaz Boot ROM FAT driver **ONLY supports MBR partition tables with a FAT32 filesystem (recommended `32 KB` allocation unit, MBR type `0x0C` FAT32 LBA)**.
- **exFAT and GPT are STRICTLY FORBIDDEN:** An exFAT card (standard on SDXC 64 GB+ cards formatted in-camera or via Windows Explorer) will fail to trigger `FFINIT.BIN` SD boot.
- **Hardware-verified capacity standard:** Cards `<= 32 GB` can be formatted natively on any OS; **full-capacity 64 GB SDXC cards (hardware-verified at `58.21 GB`, `32 KB` cluster, single MBR FAT32 partition) boot reliably without shrinking**. Because Windows Explorer hides FAT32 above 32 GB, format `> 32 GB` cards using a standard MBR + FAT32 formatter (e.g., Rufus non-bootable mode / FAT32 Format, macOS Disk Utility MS-DOS FAT + MBR, or Linux `mkfs.vfat -F 32 -s 64`).
- Safe card flashing protocol:
  1. Preserve your `DCIM/` and `FFDB/` folders if reusing a card.
  2. Delete old `FFINIT.BIN` and `FFBOOT.BIN` first and flush disk write buffers.
  3. Copy `build/sd/FFINIT.BIN` and `build/sd/FFBOOT.BIN` to the SD card root.
  4. Flush/eject cleanly and **verify read-back SHA-256 checksums** against `build/sd/SHA256SUMS` before inserting the card into the camera.

## 4. Battery-Last Cold-Start Protocol (`fujimod#809` + X-Pro3 Exact Chord)

High-Performance modes can leave X-Processor bodies in a warm/sleep state after switching OFF, which can cause the camera to skip SD-card boot or retain stale peripheral state:

1. Switch the camera **OFF**.
2. Insert the verified MBR + FAT32 SD card.
3. **Remove and reinsert the battery** (Battery-Last cold reset — mandatory for reliable SD boot).
4. **Hold top-plate `Fn1` + press the `Rear Command Dial` inward**, then switch the power lever to **ON** and release once it reaches ON.
   - **Important distinction:** X-Pro3's **front command dial is not pushable** (`pushable: false`), and **`DISP/BACK` is strictly for the stock firmware updater screen (Rescue v2)** — NOT for `Xp3 EROS` SD boot.
   - Source: upstream `fujimod` catalog `catalog/bodies/xpro3/controls.json` (`boot.sd` = `fn1_button` + `rear_command_dial.press`; `boot.firmware_update` = `disp_back_button`).
5. The green status LED illuminates almost immediately (`~0.05 s`, via clean-room `assets/loader/early_led_arm.S`) to confirm `FFINIT.BIN` is executing, followed by fast SDMA load into Live View.

## 5. Pure-RAM Modules vs Optional Mechanism B (`XP3RCP.BIN`) NVRAM Boundary

To keep internal `$BACKUP` NVRAM completely clean and safe across stock/CFW switches:

- **Pure-RAM Modules (Zero NVRAM Touch):**
  - Custom 3D LUT active slot (`STATE_BASE = 0x00DAF000`), 5-Aspect Expansion (`4:3` / `65:24` via NVRAM-safe RAM shadow locks on `0x03B9`/`0x03BD`), 35mm Light Leak (`0x07BF`/`0x07D0`), Optical Date Stamp (`0x04DB`), Portrait Beauty & Slim (`0x0611`), Physical Red Halation, and Sub-LCD Film Box state all reside strictly in volatile CFW RAM (`0x00D8A000..0x00E20000`, verified zero-overlap at build time and clear of `FONT_BIG5.FDL`).
  - Selecting a custom LUT stores stock **`PRO Neg. Std`** (`0x0B`) in `$BACKUP`, and selecting `4:3` or `65:24` stores a stock-valid fallback size/aspect in `$BACKUP`, so booting stock firmware without the SD card never encounters out-of-range enum values.
- **Optional Mechanism B (Slot-Linked IQ Presets — Default `mode=0` Opt-In):**
  - Open-source builds default to **`--recipe-mode 0` (OFF / opt-in)** so switching film simulations **never** alters your stock LIVE camera IQ settings (Grain, Clarity, Color Chrome, Tone, Color, Sharpness, NR, DR, WB, or 12-way WB Shift).
  - If you explicitly opt in via `--recipe-mode 1` (texture-only), `--recipe-mode 2` (full recipe), or an `A:\XP3RCP.BIN` file on the SD root, Mechanism B snapshots and restores LIVE settings when entering/leaving custom slots and isolates `C1..C7` custom banks (`0x01EE6258`/`0x0100F638`/`0x00C4`/`boIsCustomSetSaveMode`). However, because active LIVE IQ properties flow through stock camera setters, powering off while a Mechanism B recipe is active may persist those standard stock IQ values in `$BACKUP`. Return to a stock film simulation before powering off if you want your pre-CFW LIVE snapshot restored.

## 6. Diagnostic SD Logging (`XP3CFW.LOG`)

- By default, builds omit synchronous SD-card logging (`--enable-sd-log` is **OFF**) to avoid UI-thread SD card write stalls and maximize stability and battery efficiency.
- Only enable `--enable-sd-log` when deliberately capturing hook telemetry (`A:\XP3CFW.LOG`) for debugging.

## 7. Unbricking & Recovery (Battery-Last + Rescue v2)

- **Normal Recovery from a Hang or Boot Failure:**
  1. Switch the camera **OFF**.
  2. Remove the **battery** for at least 10 seconds and remove the **SD card**.
  3. Reinsert the battery and power on normally (without holding `Fn1` + rear dial or `DISP/BACK`). Because internal Flash is never modified, stock factory firmware boots cleanly.
  4. On your computer, re-check `FFINIT.BIN` and `FFBOOT.BIN` SHA-256 hashes and confirm the card is **MBR + FAT32 (32 KB cluster, not exFAT/GPT)**.
- **Rescue v2 Stock Recovery Card (if you ever need to re-flash official firmware):**
  1. Build a stock recovery pair via `python tools/recovery_unpack.py --dat inputs/FWUP0021.DAT --fujimod-dir <path/to/fujimod> --output build/recovery-card`.
  2. Copy `build/recovery-card/ffinit.bin`, `build/recovery-card/ffboot.bin`, and the untouched official `FWUP0021.DAT` to an **MBR + FAT32 (32 KB cluster)** SD card root.
  3. Perform the **Battery-Last Cold-Start** (`OFF` -> remove/reinsert battery -> hold `DISP/BACK` while switching `ON` -> release `DISP/BACK`) to enter the stock updater screen.
