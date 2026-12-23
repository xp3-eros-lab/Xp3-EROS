# gfx100s-fireware Packed-Stage Loader Assets (GPL-2.0-only)

This directory contains the verbatim GPL-2.0-only ARM packed-stage unpacker
corresponding source and pre-assembled 256-byte binary from
`gfx100s-fireware` (`https://github.com/jiutianzuowu/gfx100s-fireware`):

- `packed_stage.S`: Corresponding Source (`src/loader/packed_stage.S`,
  introduced in commit `b9532fbaedabb96496368830ab0f5817eb1242ba` and verified
  unchanged at `f856968`).
- `packed-stage.bin`: 256-byte assembled binary (`SHA-256:
  bf56ba38afdda36156eb28a195a61fbc9782cd3ec3d2581034d49ce567275eec`).
- `packed-stage.json`: Header (`224`) and record table (`256`) byte offsets.
- `LICENSE`: Verbatim GNU General Public License v2.0.

## Reproducible Assembly Verification

You can rebuild `packed-stage.bin` bit-for-bit from `packed_stage.S` using Zig:

```sh
zig cc -target arm-freestanding-eabi -mcpu=cortex_a7 -marm -c packed_stage.S -o packed_stage.o
zig ld.lld --image-base=0 -Ttext=0 -e gfx_packed_entry packed_stage.o -o packed_stage.elf
zig objcopy -O binary packed_stage.elf packed-stage.bin
```

Expected output: `256` bytes, SHA-256
`bf56ba38afdda36156eb28a195a61fbc9782cd3ec3d2581034d49ce567275eec`.
