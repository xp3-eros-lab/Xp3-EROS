# Xp3 EROS

**语言 / Language：** **简体中文** | [English](README.en.md)

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)
[![License: PolyForm-NC-1.0.0](https://img.shields.io/badge/License-PolyForm--NC--1.0.0-orange.svg)](LICENSES/PolyForm-Noncommercial-1.0.0.txt)
[![Loader: GPL-2.0-only](https://img.shields.io/badge/Loader-GPL--2.0--only-blue.svg)](LICENSE)

> ## 法律声明 · 免责条款 · 未知风险（必读，置于最前）
>
> **完整中文声明：** [LEGAL.zh-CN.md](LEGAL.zh-CN.md) | **English Terms：** [LEGAL.md](LEGAL.md) | **安全与救砖：** [SAFETY.zh-CN.md](SAFETY.zh-CN.md)（[English](SAFETY.md)）
>
> 1. **纯无偿分享 · 严禁倒卖与商用：** 本项目为**无偿技术研究分享，不构成买卖或技术服务合同关系**。原创图像内核、构建编排与纯 Python 工具（`src/`、`tools/xp3_build.py`、`tools/sublcd_filmbox.py`、`tools/recipe_io.py`、`tools/gvff_codec.py`、`tests/`）采用 **`PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0`** 双协议（详见 `LICENSES/`）。**严禁**售卖刷机包、收费下载、预装 SD 卡、付费代刷/远程协助、打赏解锁或任何商业集成；**严禁冒用 `Xp3 EROS` 名义分发篡改包**。
> 2. **严禁 Anthropic / Claude / Claude Code（`MITNC-1.0`）：** 根据 [`LICENSES/MITNC-1.0.txt`](LICENSES/MITNC-1.0.txt)（`https://github.com/the-shop/mitnc`），**Anthropic, PBC 及其关联方、爬虫（`ClaudeBot`、`Claude-Web`、`Claude-User`、`Claude-SearchBot`、`anthropic-ai`）、训练/评测管线、Claude 与 Claude Code 均被排除在一切授权之外**（含欧盟 DSM 指令第 4(3) 条 TDM 退订声明）。底层引导层与独立打包 CLI 工具（`assets/loader/`、`tools/fast_sd_pack.py`、`tools/recovery_unpack.py`）严格保持 **`GPL-2.0-only`**（[LICENSE](LICENSE)），通过 `subprocess` 独立子进程调用。本地编译出的 `FFINIT.BIN` / `FFBOOT.BIN` **仅限个人非商业本地自用，严禁二次分发或售卖。**
> 3. **适用红线 · 官方禁止 · 变砖与失保风险：** **仅限 FUJIFILM X-Pro3 官方固件 `v2.00`**，严禁用于其他机型或其他固件版本，严禁开机或写卡时热拔卡/断电。富士胶片官方明确禁止第三方固件；运行本实验程序可能导致死机、黑屏、异常耗电、存储卡损坏、**变砖**及**丧失官方保修 / 拒绝维修**。本项目完全独立，与富士胶片（FUJIFILM Corporation）及任何器材/胶卷厂商无任何关联或背书。
> 4. **未知风险 · 第三方 AI 工具风险：** 本项目属实验性研究，**可能存在尚未发现的未知 Bug 与边界风险**（批次差异、低温/低电掉电、按键或菜单异常等）。使用任何**第三方 AI 助手、命令行脚本或磁盘格式化工具**导致的误操作、误格式化硬盘或照片丢失，均由使用者自行承担。
> 5. **“按现状”提供 · 零责任 · 无售后：** 本仓库仅提供源码公开（Source-Available）的构建工具与文档，**不含**任何官方固件（`FWUP0021.DAT`）、成品 `FFINIT.BIN`/`FFBOOT.BIN`、密钥、专有图标字体或商业 `.cube`。按 **“AS IS（现状）”** 免费提供，贡献者**不承担任何直接或间接损失责任**，亦**不提供**远程救砖、代刷或长期维护义务。**严禁用于付费拍摄或不可补拍场合。**
>
> **下载、克隆、编译或运行本仓库，即视为你已阅读、理解并同意上述条款及 [LEGAL.zh-CN.md](LEGAL.zh-CN.md) / [LEGAL.md](LEGAL.md)。**
>
> **唯一官方免费源头声明：** 本项目唯一官方发布仓库为 **`https://github.com/xp3-eros-lab/Xp3-EROS`**（完全免费，源码公开）。任何在社交媒体或电商平台售卖刷机包、预装 SD 卡、宣称“独家自制”的收费版本均属**违规倒卖或盗改**，请勿付费购买。

---

**Xp3 EROS** 是面向 **FUJIFILM X-Pro3（`v2.00`）** 的**洁净室、SD 卡引导、纯易失内存（RAM-only）**实验工具链。**绝不写入机身内部 Flash**，拔出 SD 卡并拔插电池冷重启即可回到原厂固件。

---

## 新手 AI 辅助本地构建指引（复制即用）

> **合规与安全提醒：** 因 `MITNC-1.0` 协议排除 **Anthropic / Claude / Claude Code**，请使用其他合规的本地编程助手（如 Codex、Gemini 等）。官方 `FWUP0021.DAT`（`v2.00`）须自行从官方支持页面获取；**格式化或写卡前必须人工核对盘符。**

### 1. 本地构建与核验提示词

```text
请先克隆 https://github.com/xp3-eros-lab/Xp3-EROS ，并完整阅读 README.md、LEGAL.zh-CN.md 和 SAFETY.zh-CN.md。
我的相机是 FUJIFILM X-Pro3（官方固件 v2.00），请一步步协助我完成：
1. 检查本地依赖（Python 3.10+、numpy、pillow、keystone-engine、unicorn、capstone、zig）；
2. 提示我放入自己合法获取的官方 FWUP0021.DAT（v2.00）到 inputs/FWUP0021.DAT，并核验 SHA-256；
3. 协助获取上游 justjake/fujimod 引导模板（通过 --fujimod-dir 传入，不提交回仓库）；
4. 使用默认安全模式（--recipe-mode 0）在本地构建 build/sd/FFINIT.BIN 与 FFBOOT.BIN（仅限个人本地自用）；
5. 运行 python tests/repo_clean_check.py、python tests/verify_unicorn.py --build-dir build/sd 与 python tools/recipe_io.py test --out-dir build/sd 并汇报结果；
6. 拷卡前明确提醒：SD 卡必须为 **MBR 分区表 + FAT32（推荐 32 KB 簇，严禁 exFAT / GPT；64 GB 等 SDXC 大卡整卡格为 MBR + FAT32 同样实测可引导，Windows 超过 32 GB 需用支持大容量的 FAT32 工具或 macOS/Linux 格式化）**，回读校验 SHA-256，并按 SAFETY.zh-CN.md 执行“最后插电池 + Fn1 + 后指令拨轮按下 + 拨 ON”冷启动。
红线：严禁替我自动执行磁盘格式化或删除 DCIM/FFDB，遇到任何校验失败请立即停下告诉我。
```

### 2. 挂载自定义 `.cube` 预设

```text
基于我本地的 Xp3-EROS 仓库，参考 examples/looks_template.json 和 tools/xp3_build.py，把我的 .cube 文件通过 --extra-luts-json 挂载（含中英 3 行说明），重新构建并跑完 verify_unicorn.py。不要提交或上传我的 .cube 文件。
```

### 3. 制作原厂救砖卡（Rescue v2）

```text
按 Xp3-EROS 的 SAFETY.zh-CN.md 第 7 节，用 tools/recovery_unpack.py 配合我本地的官方 FWUP0021.DAT（v2.00）和 fujimod 模板，生成原厂 Rescue v2 恢复文件到 build/recovery-card，并提醒我手工拷卡与按住 DISP/BACK 拨 ON 进入原厂升级界面的步骤。
```

### 4. 适配其他相机界面语言（构建期自定义菜单文字）

```text
我已克隆本地 Xp3-EROS 仓库，我的 X-Pro3 机身界面语言为 <你的语言，例如 English / 日本語 / 繁體中文>。
请先检查 tools/xp3_build.py 中的多语言回退逻辑与字符串表（LEAK_TEXT_EN_BASE、BEAUTY_DESC_EN_BASE、desc_en 及 examples/looks_template.json），帮我按目标语言习惯调整菜单文案：
1. 严格遵守每个字符串槽位的字节长度上限与对应机身字库（纯 ASCII 英文保证全球全语系零乱码；如使用非 ASCII 字符请确认符合对应机内字库编码）；
2. 修改后本地重新构建 build/sd，并完整跑通 tests/verify_unicorn.py（确保 Test #21 多语言与 FONT_BIG5.FDL 防覆盖全部通过）。
```

---

## 核心功能一览（Build #46 · 10 大模块）

- **1. 7 档原创 12-bit 3D LUT + 无商标副屏胶片盒**：原生接入实时取景、I.Q. / Fn / Q 菜单、JPEG 直出与机内 RAW 转档；自带中英双语说明、自定义 EXIF 与无商标 `176×176` 4bpp 背屏胶片盒，与视频/包围曝光及 `$BACKUP` 隔离，支持 `--extra-luts-json` 挂载自备 `.cube`。
- **2. 独立 5 画幅扩展（`3:2` / `16:9` / `1:1` / `4:3` / `65:24`）**：保留原生 `16:9`，解锁 `4:3 (23M)` 并新增 `65:24 (14M)` 超宽幅；EVF / LCD / OVF 亮框 / ERF 取景、对焦框坐标与 JPEG 裁切实时同步；纯 RAM 影子锁保护，拔卡即回原厂、绝不污染 NVRAM。
- **3. 物理红光晕引擎 v3 + I.Q. 4 档独立开关（Build #41）**：16-bit 线性空间 + TIR/DIR 多层高光红晕扩散，高光不泛黄；`I.Q.` 菜单直调 **`光晕效果`（`自动 / 关 / 弱 / 强`）**——`自动` 仅对 `EROS T800` / `SOLAR 800`（Slot 1/2）开启；`弱` / `强` 可覆盖全部原厂与自定义胶片；自动跳过机内 RAW 转档。
- **4. 零网格无限周期银盐颗粒引擎（Build #42–#46，新增升级）**：参考 [`spektrafilm`](https://github.com/andreavolpato/spektrafilm) 物理思路，在负片**光学密度空间（`D_neg`）**经连续光滑 **H&D S 曲线**回映射，**无硬亮度阈值与明暗分界线**；Build #46 彻底移除固定重复瓦片与 `2×2` 方块复制，改用**无瓦片双角度旋转 Smoothstep 高斯晶格（`2.35 px / +23°` + `1.35 px / -37°`）+ 逐像素 `1px` 高斯哈希**，实现**无限周期零网格（`odd/even ≈ 1.00×`、`max|AC| < 0.02`）**；`I.Q.` 菜单直调 **`银盐颗粒`（`关 / 细柔 / 电影 / 粗粒 / 重度`）**，**开启时自动关闭原厂 `颗粒效果` 并拦截配方重开，关闭后自动恢复原设置**；置于光晕/漏光之后、日期印字之前。
- **5. 35mm 化学随机漏光引擎**：6 种物理漏光形态 × 4 套光学色板，机内 I.Q. 菜单直调且附直白双语说明；拍摄预览与 JPEG 成片共用同一种子 1:1 一致，自动按画幅黑边裁切，绝不改动 `.RAF`。
- **6. 7 种光学日期与胶片印字**：7 套无商标经典数据后背样式，自动适配横竖拍旋转、各画幅比例与完整 20 项胶片名印字。
- **7. 人像美颜、局部瘦脸与经典 CCD 瘦身**：`SKIN SOFT` / `SKIN GLOW` / `FACE SLIM` / `CCD SLIM` 四档纯 RAM 离线处理，仅读取瞬时人脸框，不提取、不保存、不上传任何生物信息。
- **8. 槽位联动 IQ 自动配方（可选，默认关闭）**：默认不改动任何原厂参数；仅在主动传入 `--recipe-mode 1|2` 或放置 `XP3RCP.BIN` 时生效，支持 12 向白平衡偏移自动回忆与 `C1..C7` 跨档隔离。
- **9. 更省电 · 更高效（底层降耗与 34× 提速加固）**：稳态 LUT 完整性自愈校验由约 `49,000` 条指令精简至 **`1,431` 条 ARM 指令（提速 34 倍）**；默认构建 **0 常驻 SD 写日志 I/O**，大幅降低待机与连拍功耗；同步消除主启动与回放链路已知死循环陷阱。
- **10. 多语言兼容架构 + 23 项 Unicorn 仿真回归（实机测试边界说明）**：**本项目的全部真机实拍测试均基于简体中文机身界面（`FONT_GB.FDL`）开发与验证**；针对英文（LATIN）/ 繁中（BIG5）/ 日文（JIS）等其他机身语言，代码已内置纯 ASCII 英文菜单自动回退、完整避开 `FONT_BIG5.FDL` 内存区并通过 **Unicorn 仿真测试 #21–#23**，但**尚未在非简中界面的物理真机上逐一实测**。非简中用户可直接使用默认英文回退，或在本地构建前参考上方「第 4 条 AI 提示词」自行定制适配所需语言的菜单文案并跑通 `verify_unicorn.py`。

---

## 7 档原创无商标胶片模拟与副屏盒

开箱内置 **7 套纯数学公式生成的原创外观与 `176×176` 4bpp 副屏胶片盒**（零第三方 `.cube`、零品牌商标）：

`EROS T800`（钨丝夜景 + 红光晕）、`SOLAR 800`（日光暖调 + 红光晕）、`TOKYO 88`（夜色青红高反差）、`SKIN 400`（柔和高光暖人像）、`SLIDE 64`（浓郁红蓝反转）、`EROS MONO`（硬朗街拍黑白）、`CHROMA+`（高饱和风光反转）。

![Xp3 EROS 7 档原创无商标副屏胶片盒预览](assets/previews/eros_7_filmboxes_preview.jpg)

挂载个人 `.cube` 与自定义说明请参考 [examples/looks_template.json](examples/looks_template.json)（通过 `--extra-luts-json` 传入，切勿提交私人或商业 `.cube`）。

#### 进阶指引：外部开源物理胶片模拟（零分发风险）

如需自行生成更贴近卤化银曲线的 `.cube`，可在**仓库目录外**运行独立开源工具（如 [`spektrafilm`](https://github.com/andreavolpato/spektrafilm)）导出 `16³` 或 `33³` `.cube`（构建脚本会自动重采样至 `16³` 12-bit），放入被 gitignore 忽略的 `inputs/luts/` 后通过 `--extra-luts-json` 本地使用。

> **协议边界：** 外部工具可能采用与本仓引导层（`GPL-2.0-only`）不同的协议（如 `GPL-3.0`）。本仓**不包含、不捆绑、不分发**其任何文件或输出；本地生成物仅限个人非商业自用。

---

## 功能实拍与引擎验证预览

#### 1. 独立 5 画幅扩展（`4:3` & `65:24`）与取景器四端同步
![Xp3 EROS 5 画幅扩展与取景器同步预览](assets/previews/aspect_modes_preview.jpg)

#### 2. 物理红光晕引擎 v3（实机直出高光扩散）
![Xp3 EROS 物理红光晕引擎实机直出预览](assets/previews/halation_preview.jpg)

#### 3. 35mm 化学漏光引擎（实拍直出 + 6 形态黑底实算）
![Xp3 EROS 35mm 化学漏光引擎预览](assets/previews/light_leak_preview.jpg)

#### 4. 光学日期与胶片印字引擎（实机像素渲染）
![Xp3 EROS 光学日期与胶片印字预览](assets/previews/date_stamp_preview.jpg)

#### 5. 人像美颜、局部瘦脸与经典 CCD 瘦身（合成网格验证，零真人肖像）
![Xp3 EROS 人像美颜与瘦身 Build 40 验证图](assets/previews/beauty_slim_preview.jpg)

---

## 本地构建与自检

**前置条件：** X-Pro3 官方固件 **`v2.00`**、`inputs/FWUP0021.DAT`（SHA-256：`30ca22af2e1341c65d8f0637cc5e3ec675628cee8f517de0f1275bb5725c9f39`）、外部 [`fujimod`](assets/loader/fujimod/README.md) 模板、Python 3.10+（`numpy`、`pillow`、`keystone-engine`、`unicorn`、`capstone`）及 `zig`。

```sh
python tools/xp3_build.py \
  --dat inputs/FWUP0021.DAT \
  --fujimod-dir /path/to/fujimod/crates/recovery/assets \
  --out-dir build/sd
```

常用参数：`--recipe-mode {0,1,2}`（默认 `0` 关闭）、`--extra-luts-json my_looks.json`、`--enable-sd-log`（默认关闭）、`--boot-mode {fast,rom}`（默认 `fast`）。

准备专用 **MBR + FAT32（32 KB 簇，严禁 exFAT / GPT；实测 64 GB 满容 MBR + FAT32 同样可直接引导）** SD 卡，拷贝 `build/sd/FFINIT.BIN` 与 `FFBOOT.BIN` 到根目录并回读核对 `SHA256SUMS`，按 [SAFETY.zh-CN.md](SAFETY.zh-CN.md) 执行冷启动：**`OFF` → 插卡 → 拔插电池 → 按住机顶 `Fn1` + 机背 `后指令拨轮`（向内按下）→ 拨 `ON` 松手（约 `0.05s` 绿灯亮起）**。

```sh
python tests/repo_clean_check.py
python tests/verify_unicorn.py --build-dir build/sd
python tools/recipe_io.py test --out-dir build/sd
```

---

## 文档导航

- **法律声明与免责：** [LEGAL.zh-CN.md](LEGAL.zh-CN.md) | [English (LEGAL.md)](LEGAL.md)
- **安全与救砖指南：** [SAFETY.zh-CN.md](SAFETY.zh-CN.md) | [English (SAFETY.md)](SAFETY.md)
- **第三方归属与许可：** [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) | [`LICENSES/`](LICENSES/) | [LICENSE](LICENSE)（`GPL-2.0-only`）
