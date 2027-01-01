/*
 * SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
 *
 * Fujifilm X-Pro3 v2.00 CFW -- Dynamic SD-Card Film Slot Loader
 * Package path: A:\XP3LOOK\LOOK_01.BIN .. LOOK_16.BIN ("XLK1", 28,672 B)
 *
 * Freestanding Thumb-2 (-Oz) in OVERLAY_CAVE5 (0x03BFE408..0x03BFEFC4).
 * Strictly zero .data / .bss / .rodata: all state, pointers, and path templates live in Xp3LookDir.
 * Never invoked during early Seg0 cold boot; runs exclusively on UI thread when [0x0199353C] != 0.
 */

#include <stdint.h>

#define XLK_DIR_MAGIC   0x31444C58u /* "XLD1" */
#define XLK_FILE_MAGIC  0x314B4C58u /* "XLK1" */
#define GVFF_MAGIC      0x46465647u /* "GVFF" */
#define XLK_FILE_BYTES  0x00007000u /* 28,672 B */
#define XLK_META_BYTES  0x00000600u /* 1,536 B */
#define XLK_DIAL_MAX    0x00000800u /* 2,048 B */
#define XLK_RLE_MAX     0x000011A0u /* 4,512 B (fits all built-in and custom 176x176 4bpp Sub-LCD RLEs) */
#define XLK_LUT_PACKED  0x00004800u /* 18,432 B */
#define MAX_LOOK_SLOTS  16u

typedef struct {
    uint32_t magic;            /* +0x00: "XLK1" = 0x314B4C58 */
    uint32_t version;          /* +0x04: 1 */
    uint32_t total_bytes;      /* +0x08: 0x7000 (28,672) */
    uint32_t payload_crc_fnv;  /* +0x0C: 32-bit FNV/rot hash over bytes 0x0040..0x7000 */
    uint32_t lut_hash;         /* +0x10: full 32 KiB unpacked lut_integrity_hash */
    uint32_t lut_fast_hash;    /* +0x14: strided lut_fast_integrity_hash */
    uint16_t sublcd_rle_len;   /* +0x18: 16..4512 */
    uint16_t dial_sel_len;     /* +0x1A: 64..2048 */
    uint16_t dial_unsel_len;   /* +0x1C: 64..2048 */
    uint16_t flags;            /* +0x1E: bit0 = has_recipe */
    uint8_t  stamp_name[12];   /* +0x20: uppercase ASCII film tag for Date Stamp */
    uint8_t  reserved[20];     /* +0x2C..+0x3F */
} XlkHeader;

typedef struct {
    uint32_t slot_packed_ptrs[16];   /* +0x000 */
    uint32_t slot_hashes[16];        /* +0x040 */
    uint32_t slot_fast_hashes[16];   /* +0x080 */
    uint32_t magic;                  /* +0x0C0: "XLD1" */
    uint32_t scan_done;              /* +0x0C4 */
    uint32_t sd_mask;                /* +0x0C8 */
    uint32_t cached_slot;            /* +0x0CC */
    uint32_t load_cnt;               /* +0x0D0 */
    uint32_t rle_ping_pong;          /* +0x0D4: toggles 0/1 across dyn_sublcd_rle_b0/b1 */
    uint32_t state_base;             /* +0x0D8 */
    uint32_t meta_base;              /* +0x0DC */
    uint32_t recipe_base;            /* +0x0E0 */
    uint32_t sublcd_store_base;      /* +0x0E4 */
    uint32_t sublcd_active_base;     /* +0x0E8 */
    uint32_t dyn_sublcd_rle_b0;      /* +0x0EC */
    uint32_t dyn_sublcd_rle_b1;      /* +0x0F0 */
    uint32_t dial_ext_base;          /* +0x0F4 */
    uint32_t dyn_packed_lut_base;    /* +0x0F8 */
    uint32_t scratch_base;           /* +0x0FC */
    uint32_t stamp_cn_addr;          /* +0x100 */
    uint32_t sd_ready_flag_addr;     /* +0x104: 0x0199353C */
    uint32_t menu_arr[3];            /* +0x108: 0x000F, 0x012F, 0x007E arr */
    uint32_t menu_x18[3];            /* +0x114: 0x000F, 0x012F, 0x007E x18 */
    uint32_t menu_st_cnt[3];         /* +0x120: 11, 11, 17 */
    uint32_t fn_get_drv;             /* +0x12C: 0x0114DC1C */
    uint32_t fn_chk_drv;             /* +0x130: 0x0114D490 */
    uint32_t fn_fopen;               /* +0x134: 0x0114E660 */
    uint32_t fn_fread;               /* +0x138: 0x0114E7C0 */
    uint32_t fn_fclose;              /* +0x13C: 0x0114E754 */
    uint32_t builtin_count;          /* +0x140: 7 */
    char     path_tmpl[28];          /* +0x144: "A:\\XP3LOOK\\LOOK_01.BIN\0" */
    uint32_t scratch_busy_addr;      /* +0x160: SCRATCH_BUSY_BASE + 0x0D (1 during JPEG encode optical pass) */
} Xp3LookDir;

typedef int      (*fn_get_drv_t)(int slot);
typedef int      (*fn_chk_drv_t)(int drv);
typedef uint32_t (*fn_fopen_t)(const char *path, int mode);
typedef uint32_t (*fn_fread_t)(uint32_t fh, uint32_t bytes, void *dst);
typedef int      (*fn_fclose_t)(uint32_t fh, int a1, int a2);

static void copy_bytes(uint8_t *dst, const uint8_t *src, uint32_t n) {
    for (uint32_t i = 0; i < n; i++) dst[i] = src[i];
}

static int resolve_sd_drive(const Xp3LookDir *dir) {
    fn_get_drv_t get_drv = (fn_get_drv_t)(uintptr_t)dir->fn_get_drv;
    fn_chk_drv_t chk_drv = (fn_chk_drv_t)(uintptr_t)dir->fn_chk_drv;
    for (int s = 0; s < 2; s++) {
        int d = get_drv(s);
        if (d >= 0x41 && d <= 0x5A) {
            if (chk_drv(d) == 0) return d;
        }
    }
    return 0;
}

static int read_and_verify_xlk(const Xp3LookDir *dir, int drv, uint32_t slot, uint8_t *scratch) {
    char path[28];
    for (uint32_t i = 0; i < 24; i++) path[i] = dir->path_tmpl[i];
    path[0] = (char)drv;
    uint32_t tens = (slot >= 10u) ? 1u : 0u;
    uint32_t ones = (slot >= 10u) ? (slot - 10u) : slot;
    path[16] = (char)('0' + tens);
    path[17] = (char)('0' + ones);

    fn_fopen_t  f_open  = (fn_fopen_t)(uintptr_t)dir->fn_fopen;
    fn_fread_t  f_read  = (fn_fread_t)(uintptr_t)dir->fn_fread;
    fn_fclose_t f_close = (fn_fclose_t)(uintptr_t)dir->fn_fclose;

    uint32_t fh = f_open(path, 0);
    if (fh == 0) return 0;
    uint32_t got = f_read(fh, XLK_FILE_BYTES, scratch);
    f_close(fh, 0, 0);
    if (got != XLK_FILE_BYTES) return 0;

    const XlkHeader *hdr = (const XlkHeader *)(const void *)scratch;
    if (hdr->magic != XLK_FILE_MAGIC || hdr->version != 1u || hdr->total_bytes != XLK_FILE_BYTES) {
        return 0;
    }
    if (hdr->sublcd_rle_len < 16u || hdr->sublcd_rle_len > XLK_RLE_MAX) return 0;
    if (hdr->dial_sel_len < 64u || hdr->dial_sel_len > XLK_DIAL_MAX) return 0;
    if (hdr->dial_unsel_len < 64u || hdr->dial_unsel_len > XLK_DIAL_MAX) return 0;

    const uint32_t *wp = (const uint32_t *)(const void *)(scratch + 0x40);
    uint32_t h = 0x5A3C96E1u;
    for (uint32_t i = 0; i < (XLK_FILE_BYTES - 0x40u) / 4u; i++) {
        h = (h ^ wp[i]) + 0x9E3779B9u;
        h = (h << 5) | (h >> 27);
    }
    if (h != hdr->payload_crc_fnv) return 0;

    if (*(const uint32_t *)(const void *)(scratch + 0x0260) != GVFF_MAGIC) return 0;
    if (*(const uint32_t *)(const void *)(scratch + 0x0660) != GVFF_MAGIC) return 0;
    if (*(const uint32_t *)(const void *)(scratch + 0x0E60) != GVFF_MAGIC) return 0;
    return 1;
}

static void stage_active_buffers(Xp3LookDir *dir, uint32_t slot, const uint8_t *scratch) {
    uint32_t idx = slot - 1u;
    uint32_t pp = dir->rle_ping_pong ^ 1u;
    dir->rle_ping_pong = pp;
    uint32_t rle_dst = pp ? dir->dyn_sublcd_rle_b1 : dir->dyn_sublcd_rle_b0;
    uint32_t rle_off = rle_dst - dir->sublcd_store_base;
    copy_bytes((uint8_t *)(uintptr_t)rle_dst, scratch + 0x1660u, XLK_RLE_MAX);
    uint32_t *sub_offs = (uint32_t *)(uintptr_t)dir->sublcd_store_base;
    for (uint32_t s = 0u; s < MAX_LOOK_SLOTS; s++) {
        if (s != idx && sub_offs[s] == rle_off) {
            sub_offs[s] = 0x40u;
        }
    }
    sub_offs[idx] = rle_off;
    uint32_t *sub_act = (uint32_t *)(uintptr_t)dir->sublcd_active_base;
    if (*sub_act == slot) {
        *sub_act = 0u;
    }

    uint32_t lut_dst = (slot <= dir->builtin_count && dir->slot_packed_ptrs[idx] != 0u)
        ? dir->slot_packed_ptrs[idx]
        : dir->dyn_packed_lut_base;
    if (lut_dst == dir->dyn_packed_lut_base) {
        for (uint32_t s = 0u; s < MAX_LOOK_SLOTS; s++) {
            if (s != idx && dir->slot_packed_ptrs[s] == lut_dst) {
                dir->slot_packed_ptrs[s] = 0u;
            }
        }
    }
    copy_bytes((uint8_t *)(uintptr_t)lut_dst, scratch + 0x2800u, XLK_LUT_PACKED);
    dir->slot_packed_ptrs[idx] = lut_dst;

    *(volatile uint32_t *)(uintptr_t)(dir->state_base + 0x70u) = 0u;
    dir->cached_slot = slot;
    dir->load_cnt++;
}

static void extend_film_menus(const Xp3LookDir *dir, uint32_t idx, uint32_t menu_row) {
    for (uint32_t m = 0; m < 3u; m++) {
        uint32_t st = dir->menu_st_cnt[m];
        uint32_t *arr = (uint32_t *)(uintptr_t)dir->menu_arr[m];
        uint32_t *x18 = (uint32_t *)(uintptr_t)dir->menu_x18[m];

        const uint32_t *tmpl = x18 + st * 12u;
        uint32_t *row_x18 = x18 + (st + menu_row) * 12u;
        for (uint32_t w = 0; w < 12u; w++) {
            uint32_t v = tmpl[w];
            uint32_t top = v >> 24;
            if (top == 0xFCu) {
                v += idx;
            } else if (top == 0xFAu && ((v >> 8) & 0xFFFFu) == 0u) {
                v += idx * 2u;
            }
            row_x18[w] = v;
        }
        arr[(st + menu_row) * 2u + 0u] = 0x81u + idx;
        arr[(st + menu_row) * 2u + 1u] = 0u;

        uint32_t end_r = st + menu_row + 1u;
        arr[end_r * 2u + 0u] = 0x7FFFFFFEu;
        arr[end_r * 2u + 1u] = 0u;
        uint32_t *end_x18 = x18 + end_r * 12u;
        for (uint32_t w = 0; w < 12u; w++) {
            end_x18[w] = 0xFFFFFFFFu;
        }
    }
}

__attribute__((section(".text.xpro3_xp3look_sync")))
uint32_t xpro3_xp3look_sync(Xp3LookDir *dir, uint32_t req_slot) {
    if (!dir || dir->magic != XLK_DIR_MAGIC) return 0u;
    if (*(volatile uint32_t *)(uintptr_t)dir->sd_ready_flag_addr == 0u) return 0u;

    uint32_t req_ok = (req_slot >= 1u && req_slot <= MAX_LOOK_SLOTS);
    if (dir->scan_done != 0u) {
        if (!req_ok || (dir->sd_mask & (1u << (req_slot - 1u))) == 0u) return 0u;
        if (dir->cached_slot == req_slot) return 1u;
    }

    volatile uint8_t *busy = (dir->scratch_busy_addr != 0u)
        ? (volatile uint8_t *)(uintptr_t)dir->scratch_busy_addr
        : (volatile uint8_t *)0;
    if (busy) {
        if (*busy != 0u) return 0u;
        *busy = 1u;
    }

    uint8_t *scratch = (uint8_t *)(uintptr_t)dir->scratch_base;
    int drv = 0;
    uint32_t ret = 0u;

    if (dir->scan_done == 0u) {
        drv = resolve_sd_drive(dir);
        if (drv != 0) {
            dir->scan_done = 1u;
            uint32_t cur_max = *(volatile uint32_t *)(uintptr_t)(dir->state_base + 0x04u);
            uint32_t menu_row = cur_max;
            for (uint32_t slot = 1u; slot <= MAX_LOOK_SLOTS; slot++) {
                if (!read_and_verify_xlk(dir, drv, slot, scratch)) continue;

                const XlkHeader *hdr = (const XlkHeader *)(const void *)scratch;
                uint32_t idx = slot - 1u;

                if (hdr->flags & 1u) {
                    copy_bytes((uint8_t *)(uintptr_t)(dir->recipe_base + 0x10u + idx * 32u), scratch + 0x0040u, 32u);
                }

                uint32_t m_off = dir->meta_base + idx * XLK_META_BYTES;
                copy_bytes((uint8_t *)(uintptr_t)m_off, scratch + 0x0060u, XLK_META_BYTES);
                uint32_t *m_ptrs = (uint32_t *)(uintptr_t)m_off;
                m_ptrs[0] = m_off + 0x010u;
                m_ptrs[1] = m_off + 0x030u;
                m_ptrs[2] = m_off + 0x070u;
                m_ptrs[3] = m_off + 0x0B0u;
                uint16_t exif_code = (uint16_t)(0x0901u + idx);
                uint8_t *m_bytes = (uint8_t *)(uintptr_t)m_off;
                m_bytes[0x0F5u] = (uint8_t)(exif_code & 0xFFu);
                m_bytes[0x0F6u] = (uint8_t)(exif_code >> 8);

                uint32_t d_slot = dir->dial_ext_base + 0x80u + idx * (2u * XLK_DIAL_MAX);
                copy_bytes((uint8_t *)(uintptr_t)d_slot, scratch + 0x0660u, XLK_DIAL_MAX);
                copy_bytes((uint8_t *)(uintptr_t)(d_slot + XLK_DIAL_MAX), scratch + 0x0E60u, XLK_DIAL_MAX);
                uint32_t *sel_ptrs = (uint32_t *)(uintptr_t)dir->dial_ext_base;
                uint32_t *unsel_ptrs = (uint32_t *)(uintptr_t)(dir->dial_ext_base + 0x40u);
                sel_ptrs[idx] = d_slot;
                unsel_ptrs[idx] = d_slot + XLK_DIAL_MAX;

                uint8_t *st_nm = (uint8_t *)(uintptr_t)(dir->stamp_cn_addr + slot * 12u);
                copy_bytes(st_nm, hdr->stamp_name, 12u);
                st_nm[11] = 0u;

                dir->slot_hashes[idx] = hdr->lut_hash;
                dir->slot_fast_hashes[idx] = hdr->lut_fast_hash;
                dir->sd_mask |= (1u << idx);

                if (slot > cur_max) {
                    cur_max = slot;
                    *(volatile uint32_t *)(uintptr_t)(dir->state_base + 0x04u) = cur_max;
                    extend_film_menus(dir, idx, menu_row);
                    menu_row++;
                }

                if (slot <= dir->builtin_count || slot == req_slot || dir->cached_slot == 0u) {
                    stage_active_buffers(dir, slot, scratch);
                }
            }
        }
    }

    if (req_ok && (dir->sd_mask & (1u << (req_slot - 1u))) != 0u) {
        if (dir->cached_slot == req_slot) {
            ret = 1u;
        } else {
            if (drv == 0) drv = resolve_sd_drive(dir);
            if (drv != 0 && read_and_verify_xlk(dir, drv, req_slot, scratch)) {
                stage_active_buffers(dir, req_slot, scratch);
                ret = 1u;
            }
        }
    }

    if (busy) *busy = 0u;
    return ret;
}
