# 安全规范与救砖指南（Xp3 EROS）

**语言 / Language：** **简体中文** | [English](SAFETY.md)

在构建或将本项目生成的 SD 卡插入相机之前，请务必完整阅读本指南。

> **仅提供开源构建工具与文档：** 本仓库仅发布源代码、构建脚本与技术文档，**不分发**预编译固件镜像（`FFINIT.BIN`、`FFBOOT.BIN`）或富士官方固件（`FWUP0021.DAT`）。**严禁售卖刷机包、预装 SD 卡或提供收费代刷服务**（详见 [LEGAL.zh-CN.md](LEGAL.zh-CN.md) 与 [LEGAL.md](LEGAL.md)）。富士官方明确禁止非官方固件，存在变砖与失去保修风险；在自有设备上运行 SD 卡引导软件的一切风险由使用者自行承担。

---

## 1. 严格 SD 卡引导 · 纯 RAM 运行（零内部 Flash 写入）

- 所有自制固件镜像仅在冷启动时从 SD 卡加载至易失性内存（DRAM）运行。
- 本项目**从不**修改 `FWUP0021.DAT`，**从不**写入相机内部 NOR/NAND Flash，运行期亦**从不**改动只读（`R-X` / `R--`）固件段。
- 拔出 SD 卡并执行断电冷重启（拔插电池），即可立即恢复完全未改动的原厂固件。

## 2. 官方固件 v2.00 强校验

- 构建严格要求使用官方 X-Pro3 **v2.00** 固件（`FWUP0021.DAT`，精确 SHA-256：`30ca22af2e1341c65d8f0637cc5e3ec675628cee8f517de0f1275bb5725c9f39`）。
- 任何文件大小、版本或校验和不匹配都会导致构建器立即中止。

## 3. SD 卡格式铁律：**仅限 MBR + FAT32（32 KB 簇），严禁 exFAT / GPT**

- **关键警告：** X-Processor 4 Topaz Boot ROM 的 FAT 驱动**仅支持 MBR 分区表 + FAT32 文件系统（推荐 `32 KB` 簇 / 分区类型 `0x0C` FAT32 LBA）**。
- **严禁使用 exFAT 或 GPT 分区：** 64 GB 以上 SDXC 卡在相机内或 Windows 资源管理器中默认格式化的 exFAT 无法触发 `FFINIT.BIN` 引导。
- **实机验证容量标准：** `<= 32 GB` SDHC 卡可直接用系统自带工具格式化为 MBR + FAT32；**64 GB（实测满容 `58.21 GB`，`32 KB` 簇）等大卡只要整卡格式化为单分区 MBR + FAT32（非 exFAT），无需缩容同样可稳定点亮引导**。Windows 图形界面对 >32 GB 分区隐藏了 FAT32 选项，可使用开源 FAT32 格式化工具（如 Rufus 非引导模式 / FAT32 Format）或在 macOS（磁盘工具 MS-DOS FAT + MBR）/ Linux（`mkfs.vfat -F 32 -s 64`）格式化。
- 安全拷卡步骤：
  1. 若复用已有存储卡，请先保留原有 `DCIM/` 与 `FFDB/` 目录。
  2. 先删除旧的 `FFINIT.BIN` 与 `FFBOOT.BIN`，刷新磁盘写缓存。
  3. 将 `build/sd/FFINIT.BIN` 与 `build/sd/FFBOOT.BIN` 复制到 SD 卡根目录。
  4. 安全弹出后重新插入或回读，**核对 SHA-256 与 `build/sd/SHA256SUMS` 完全一致**，再插入相机。

## 4. “最后插电池”冷启动流程（`fujimod#809` + X-Pro3 官方键位）

高性能模式可能让机身在拨到 OFF 后仍停留在热休眠/浅睡状态，从而跳过 SD 卡引导或保留旧外设状态：

1. 将相机拨至 **OFF**。
2. 插入已校验的 **MBR + FAT32** SD 卡。
3. **取出并重新插入电池**（冷复位是可靠 SD 卡启动的关键步骤）。
4. **同时按住机顶 `Fn1` 按键（快门旁）+ 机背 `后指令拨轮`（向内按下）不放**，将电源开关拨到 **ON**，到位后松开按键。
   - **重要区分（切勿搞混）：** X-Pro3 的**前指令拨轮不支持按下**；**`DISP/BACK` 仅用于进入原厂固件升级界面（Rescue v2）**，不是启动 `Xp3 EROS`（SD 卡引导）的按键。
   - 键位来源：上游 `fujimod` 官方控件清单 `catalog/bodies/xpro3/controls.json`（`boot.sd` = `fn1_button` + `rear_command_dial.press`；`boot.firmware_update` = `disp_back_button`）。
5. 绿色状态指示灯会几乎立刻亮起（约 `0.05 s`，来自洁净室 `assets/loader/early_led_arm.S`），确认 `FFINIT.BIN` 已启动，随后通过快速 SDMA 加载进入实时取景。

## 5. 纯 RAM 模块与可选 Mechanism B（`XP3RCP.BIN`）NVRAM 边界

为确保原厂 `$BACKUP` NVRAM 在原厂/自制切换间完全干净安全：

- **纯 RAM 模块（零 NVRAM 写入）：**
  - 自定义 3D LUT 当前档位（`STATE_BASE = 0x00DAF000`）、5 画幅扩展（`4:3` / `65:24`，通过 `0x03B9`/`0x03BD` NVRAM 安全 RAM 影子锁）、35mm 漏光（`0x07BF`/`0x07D0`）、光学日期印字（`0x04DB`）、人像美颜与瘦身（`0x0611`）、物理红光晕与小副屏胶片盒状态均只存在易失性 CFW RAM（`0x00D8A000..0x00E20000`，构建期自动断言零重叠并完全避开 `FONT_BIG5.FDL`）。
  - 选中自定义 LUT 时 `$BACKUP` 只写入原厂合法值 **`PRO Neg. Std`**（`0x0B`），选中 `4:3` 或 `65:24` 时也只写入原厂合法画幅值，拔卡原厂启动绝不会读到越界枚举。
- **可选 Mechanism B（档位联动 IQ 预设，默认 `mode=0` 关闭）：**
  - 开源版本默认 **`--recipe-mode 0`（关闭）**，切换胶片模拟**不会**修改你原厂实时设置（颗粒、清晰度、色彩效果、影调、色彩、锐度、降噪、DR、白平衡、12 向白平衡偏移）。
  - 若主动开启 `--recipe-mode 1`（仅纹理）、`--recipe-mode 2`（完整配方）或在 SD 根目录放置 `A:\XP3RCP.BIN`，Mechanism B 会在切入/切出自定义档位时快照并恢复原厂实时设置，并隔离 `C1..C7` 自定义组（`0x01EE6258`/`0x0100F638`/`0x00C4`/`boIsCustomSetSaveMode`）。但由于实时 IQ 参数通过原厂 setter 生效，在 Mechanism B 配方激活时直接关机可能会将标准原厂 IQ 值存入 `$BACKUP`。若希望恢复进 CFW 前的原厂快照，请在关机前切回任意原厂胶片模拟。

## 6. 诊断日志（`XP3CFW.LOG`）

- 默认构建**关闭**同步 SD 卡日志（`--enable-sd-log` 默认为 **OFF**），避免 UI 线程写卡卡顿，保证稳定性与续航。
- 仅在刻意排查钩子时才使用 `--enable-sd-log` 采集 `A:\XP3CFW.LOG`。

## 7. 异常恢复与救砖（冷复位 + Rescue v2）

- **卡死 / 无法开机的常规恢复：**
  1. 将相机拨至 **OFF**。
  2. **取出电池至少 10 秒**，并**拔出 SD 卡**。
  3. 仅装回电池，不按任何键正常开机。由于内部 Flash 从未被改动，原厂固件会干净启动。
  4. 在电脑上重新核对 `FFINIT.BIN` 与 `FFBOOT.BIN` 的 SHA-256，并确认 SD 卡为 **MBR + FAT32（32 KB 簇，非 exFAT / GPT）**。
- **Rescue v2 原厂救砖卡（如需重刷官方固件）：**
  1. 运行 `python tools/recovery_unpack.py --dat inputs/FWUP0021.DAT --fujimod-dir <fujimod路径> --output build/recovery-card`。
  2. 将 `build/recovery-card/ffinit.bin`、`build/recovery-card/ffboot.bin` 与未改动的官方 `FWUP0021.DAT` 放到 **MBR + FAT32（32 KB 簇）** SD 卡根目录。
  3. 执行**“最后插电池”冷启动**（`OFF` -> 拔插电池 -> 按住 `DISP/BACK` 拨 `ON` -> 松开 `DISP/BACK`）即可进入原厂升级界面。
