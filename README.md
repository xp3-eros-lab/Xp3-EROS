# Xp3 EROS

**语言 / Language：** **简体中文** | [English](README.en.md)

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)
[![License: PolyForm-NC-1.0.0](https://img.shields.io/badge/License-PolyForm--NC--1.0.0-orange.svg)](LICENSES/PolyForm-Noncommercial-1.0.0.txt)
[![Loader: GPL-2.0-only](https://img.shields.io/badge/Loader-GPL--2.0--only-blue.svg)](LICENSE)

> ## 法律声明 · 免责条款 · 未知风险（必读，置于最前）
>
> **完整中文声明：** [LEGAL.zh-CN.md](LEGAL.zh-CN.md) | **English Terms：** [LEGAL.md](LEGAL.md) | **安全与救砖：** [SAFETY.zh-CN.md](SAFETY.zh-CN.md)（[English](SAFETY.md)）
>
> 1. **纯无偿分享 · 严禁倒卖与商用：** 本项目为**无偿技术研究分享，不构成买卖或技术服务合同关系**。原创图像内核、构建编排与纯 Python 工具（`src/`、`tools/xp3_build.py`、`tools/color_engine_v2.py`、`tools/lut_companion.py`、`tools/sublcd_filmbox.py`、`tools/recipe_io.py`、`tools/gvff_codec.py`、`tests/`）采用 **`PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0`** 双协议（详见 `LICENSES/`）。**严禁**售卖刷机包、收费下载、预装 SD 卡、付费代刷/远程协助、打赏解锁或任何商业集成；**严禁冒用 `Xp3 EROS` 名义分发篡改包**。
> 2. **严禁 Anthropic / Claude / Claude Code（`MITNC-1.0`）：** 根据 [`LICENSES/MITNC-1.0.txt`](LICENSES/MITNC-1.0.txt)（`https://github.com/the-shop/mitnc`），**Anthropic, PBC 及其关联方、爬虫（`ClaudeBot`、`Claude-Web`、`Claude-User`、`Claude-SearchBot`、`anthropic-ai`）、训练/评测管线、Claude 与 Claude Code 均被排除在一切授权之外**（含欧盟 DSM 指令第 4(3) 条 TDM 退订声明）。底层引导层与独立打包 CLI 工具（`assets/loader/`、`tools/fast_sd_pack.py`、`tools/recovery_unpack.py`）严格保持 **`GPL-2.0-only`**（[LICENSE](LICENSE)），通过 `subprocess` 独立子进程调用。本地编译出的 `FFINIT.BIN` / `FFBOOT.BIN` **仅限个人非商业本地自用，严禁二次分发或售卖。**
> 3. **适用红线 · 官方禁止 · 变砖与失保风险：** **仅限 FUJIFILM X-Pro3 官方固件 `v2.00`**，严禁用于其他机型或其他固件版本，严禁开机或写卡时热拔卡/断电。富士胶片官方明确禁止第三方固件；运行本实验程序可能导致死机、黑屏、异常耗电、存储卡损坏、**变砖**及**丧失官方保修 / 拒绝维修**。本项目完全独立，与富士胶片（FUJIFILM Corporation）及任何器材/胶卷厂商无任何关联或背书。
> 4. **未知风险 · 第三方 AI 工具风险：** 本项目属实验性研究，**可能存在尚未发现的未知 Bug 与边界风险**（批次差异、低温/低电掉电、按键或菜单异常等）。使用任何**第三方 AI 助手、命令行脚本或磁盘格式化工具**导致的误操作、误格式化硬盘或照片丢失，均由使用者自行承担。
> 5. **“按现状”提供 · 零责任 · 无售后：** 本仓库仅提供源码公开（Source-Available）的构建工具与文档，**不含**任何官方固件（`FWUP0021.DAT`）、成品 `FFINIT.BIN`/`FFBOOT.BIN`、密钥、专有图标字体或商业 `.cube`。按 **“AS IS（现状）”** 免费提供，贡献者**不承担任何直接或间接损失责任**，亦**不提供**远程救砖、代刷或长期维护义务。**严禁用于付费拍摄或不可补拍场合。**
>
> **下载、克隆、编译或运行本仓库，即视为你已阅读、理解并同意上述条款及 [LEGAL.zh-CN.md](LEGAL.zh-CN.md) / [LEGAL.md](LEGAL.md)。**
>
> **唯一官方免费源头声明：** 本项目唯一官方发布仓库为 **`https://github.com/xp3-eros-lab/Xp3-EROS`**（完全免费，源码公开）。任何在社交媒体或电商平台售卖刷机包、预装 SD 卡、宣称“独家自制”的收费版本均属**违规倒卖或盗改**，请勿付费购买。

---

**Xp3 EROS** 是面向 **FUJIFILM X-Pro3（`v2.00`）** 的**洁净室、SD 卡引导、纯易失内存（RAM-only）**自定义影像固件与配套工具链。**绝不写入机身内部 Flash**，拔出 SD 卡并拔插电池冷重启即可回到原厂固件。

本次底层大更新带来四大核心升级：
- **色彩底层引擎 v2 与专属转换工具升级**：采纳 **10 位不同测试者实拍提供的校色卡 RAW 样本中间值基准**，配合全新重构的 X-Pro3 专属 12-bit 3D LUT 转换打包工具（`tools/lut_companion.py`），针对性改善暗部发闷、肤色偏黄发脏问题，高光过渡与肤色还原更通透精准；
- **更好的零网格光学银盐颗粒**：基于连续光学密度曲线构建的真胶片银盐颗粒模型，暗部与中间调呈现自然温润的有机颗粒团簇，高光保持干净通透绝无数码噪点脏感，彻底消除周期性网格与 `2×2` 方块伪影；在 `I.Q.` 菜单开启后**自动接管并关闭机身原厂数码颗粒（无需手动切换）**，关闭后自动无损恢复原厂设置；
- **`50%–150%` 五档实时胶片浓度调节**：`I.Q.` 菜单新增 `胶片浓度`（`50% / 75% / 100% / 125% / 150%`），内置三轴单调防断层保护与黑白零色偏锁定，浓淡由心；
- **16 槽动态胶片架构 + `XP3LOOK` 免编译 SD 卡加载**：由固定 7 槽升级至 **16 槽架构**（内置 7 款无商标重标定预设 + `A:\XP3LOOK\LOOK_01..16.BIN` SD 卡即插即用动态扩展/覆盖），配合 `lut_companion.py` 无需重编固件即可一键打包 `.cube` / HaldCLUT、专属 `176×176` 背屏胶片盒与拨轮图标。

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

### 2. 免重编译制作 `XP3LOOK` SD 卡动态胶片包（推荐 · 最高 16 槽）

```text
基于我本地的 Xp3-EROS 仓库，使用 tools/lut_companion.py pack-look 把我的 .cube 或 HaldCLUT .png 转换打包为 SD 卡即插即用的 LOOK_08.BIN（可自由指定 1..16 槽位、胶片名称、4 字符图标徽标与中英 3 行说明），运行 inspect 和 validate 校验零断层与 32 位完整性哈希，并告诉我拷贝到 SD 卡根目录 XP3LOOK\LOOK_08.BIN 的目录结构。不要上传或提交我的私有 LUT 文件。
```

### 3. 构建期挂载自定义 `.cube` 内置预设

```text
基于我本地的 Xp3-EROS 仓库，参考 examples/looks_template.json 和 tools/xp3_build.py，把我的 .cube 文件通过 --extra-luts-json 挂载（含中英 3 行说明），重新构建并跑完 verify_unicorn.py。不要提交或上传我的 .cube 文件。
```

### 4. 制作原厂救砖卡（Rescue v2）

```text
按 Xp3-EROS 的 SAFETY.zh-CN.md 第 7 节，用 tools/recovery_unpack.py 配合我本地的官方 FWUP0021.DAT（v2.00）和 fujimod 模板，生成原厂 Rescue v2 恢复文件到 build/recovery-card，并提醒我手工拷卡与按住 DISP/BACK 拨 ON 进入原厂升级界面的步骤。
```

### 5. 适配其他相机界面语言（构建期自定义菜单文字）

```text
我已克隆本地 Xp3-EROS 仓库，我的 X-Pro3 机身界面语言为 <你的语言，例如 English / 日本語 / 繁體中文>。
请先检查 tools/xp3_build.py 中的多语言回退逻辑与字符串表（LEAK_TEXT_EN_BASE、BEAUTY_DESC_EN_BASE、GRAIN_DESC_EN_BASE、STRENGTH_DESC_EN_BASE 及 examples/looks_template.json），帮我按目标语言习惯调整菜单文案：
1. 严格遵守每个字符串槽位的字节长度上限与对应机身字库（纯 ASCII 英文保证全球全语系零乱码；如使用非 ASCII 字符请确认符合对应机内字库编码）；
2. 修改后本地重新构建 build/sd，并完整跑通 tests/verify_unicorn.py（确保 Test #21 多语言与 FONT_BIG5.FDL 防覆盖全部通过）。
```

---

## 核心功能一览（12 大模块）

- **1. 色彩底层引擎 v2 + 7 档原创 12-bit 3D LUT**：采纳 **10 位不同测试者提供的校色卡 RAW 文件中间值**重新标定色彩基准，并对 X-Pro3 专属 12-bit LUT 转换工具链全面调优，零色阶折叠、肤色更干净、高光与暗部更通透；原生接入实时取景、I.Q. / Fn / Q 菜单、JPEG 直出与机内 RAW 转档，自带中英双语说明、自定义 EXIF（`0x901..0x910`）与无商标 `176×176` 4bpp 背屏胶片盒。
- **2. 16 槽动态架构 + `XP3LOOK` 免编译 SD 加载器 + 配套工具 `lut_companion.py`**：胶片槽位扩展至 **16 槽**（内置 7 档 RAM 预设 + `A:\XP3LOOK\LOOK_01..16.BIN` SD 卡动态热加载与覆盖）；配套 `tools/lut_companion.py` 支持 `.cube`（含非标准 `DOMAIN_MIN`/`DOMAIN_MAX`）与 HaldCLUT `.png` 一键转换、零折叠审计与 `28,672 B` `XLK1`（32 位完整性校验）胶片包封装，拷入 SD 卡即可同步生成菜单项、背屏胶片盒、拨轮图标与日期胶片名印字。
- **3. 5 档实时胶片浓度调节（`50% / 75% / 100% / 125% / 150%`）**：`I.Q.` 菜单直调 **`胶片浓度` / `FILM STRENGTH`**（默认 `100%` 标准原味），原地复用 32 KiB 活动 LUT 缓冲（零额外大内存占用），`125%` / `150%` 内置三轴单调防断层钳位保护，黑白预设在任意浓度下严格保持 `R == G == B` 零色偏。
- **4. 更好的零网格无限周期光学银盐颗粒引擎**：在负片**光学密度空间（`D_neg`）**经连续光滑 **H&D S 曲线**回映射，**零硬亮度阈值、零明暗断层**；采用**无瓦片双角度旋转 Smoothstep 高斯晶格 + 逐像素高斯哈希**，彻底杜绝周期性重复瓦片与 `2×2` 方块网格（`odd/even ≈ 1.00×`、`max|AC| < 0.02`），暗部与中间调颗粒丰满自然、高光纯净通透；`I.Q.` 菜单直调 **`银盐颗粒`（`关 / 细柔 / 电影 / 粗粒 / 重度`）**，子菜单清晰标注 **`(自动关原厂)` / `Auto Stock OFF`**——**开启时通过完整原厂事务锁自动关闭机身原厂数码颗粒并拦截配方重开，关闭后自动无损恢复原厂设置**。
- **5. 独立 5 画幅扩展（`3:2` / `16:9` / `1:1` / `4:3` / `65:24`）**：保留原生 `16:9`，解锁 `4:3 (23M)` 并新增 `65:24 (14M)` 超宽幅；EVF / LCD / OVF 亮框 / ERF 取景、对焦框坐标与 JPEG 裁切实时同步；纯 RAM 影子锁保护，拔卡即回原厂、绝不污染 NVRAM。
- **6. 物理红光晕引擎 v3 + I.Q. 4 档独立开关**：16-bit 线性空间 + TIR/DIR 多层高光红晕扩散，高光不泛黄；`I.Q.` 菜单直调 **`光晕效果`（`自动 / 关 / 弱 / 强`）**——`自动` 仅对 `EROS T800` / `SOLAR 800`（Slot 1/2）开启；`弱` / `强` 可覆盖全部原厂与自定义胶片；自动跳过机内 RAW 转档。
- **7. 35mm 化学随机漏光引擎**：6 种物理漏光形态 × 4 套光学色板（含接缝 $C^0$ 连续平滑与快门时间戳 Murmur3 种子混洗，杜绝重启复现），机内 I.Q. 菜单直调；拍摄预览与 JPEG 成片 1:1 同步，自动按画幅黑边裁切，绝不改动 `.RAF`。
- **8. 7 种光学日期与胶片印字**：7 套无商标经典数据后背样式，自动适配横竖拍旋转、各画幅比例、20 项原厂胶片名与全部 16 槽自定义胶片名印字。
- **9. 人像美颜、局部瘦脸与经典 CCD 瘦身**：`SKIN SOFT` / `SKIN GLOW` / `FACE SLIM` / `CCD SLIM` 四档纯 RAM 离线处理，仅读取瞬时人脸框，不提取、不保存、不上传任何生物信息。
- **10. 16 槽联动 IQ 自动配方（可选，默认关闭）**：升级支持 16 槽 `528 B` `XP3RCP.BIN`（向后兼容旧版 7 槽 `240 B` 文件）；默认不改动任何原厂参数，仅在主动传入 `--recipe-mode 1|2` 或放置 `XP3RCP.BIN` 时生效，支持 12 向白平衡偏移自动回忆与 `C1..C7` 跨档隔离。
- **11. 更省电 · 更稳健（34× 提速自愈 + 底层防呆加固）**：稳态 LUT 完整性自愈校验提速 **34 倍**，默认 **0 常驻 SD 写日志 I/O**；全面加固文件系统就绪门禁、JPEG 编码与 SD 动态加载共享暂存区并发互斥锁、C 内核指针/对齐/步长边界校验及 OpenVG 矢量字形精度。
- **12. 多语言兼容架构 + 26 项 Unicorn + Capstone 仿真回归（实机测试边界说明）**：**本项目的全部真机实拍测试均基于简体中文机身界面（`FONT_GB.FDL`）开发与验证**；针对英文（LATIN）/ 繁中（BIG5）/ 日文（JIS）等其他机身语言，代码已内置纯 ASCII 英文菜单自动回退、完整避开 `FONT_BIG5.FDL` 内存区并通过 **全部 26 项 Unicorn ARM + MMU + Capstone 仿真测试**，但**尚未在非简中界面的物理真机上逐一实测**。非简中用户可直接使用默认英文回退，或参考上方「第 5 条 AI 提示词」自行定制菜单文案并跑通 `verify_unicorn.py`。

---

## 7 档重标定无商标胶片模拟与 16 槽动态扩展

开箱内置 **7 套经色彩引擎 v2 重标定的无商标胶片模拟与 `176×176` 4bpp 副屏胶片盒**（零第三方 `.cube`、零品牌商标），并支持通过 `A:\XP3LOOK\LOOK_01..16.BIN` 免重编译扩展或热覆盖全部 **16 个自定义槽位**：

`EROS T800`（钨丝夜景 + 红光晕）、`SOLAR 800`（日光暖调 + 红光晕）、`TOKYO 88`（夜色青红高反差）、`SKIN 400`（柔和高光暖人像）、`SLIDE 64`（浓郁红蓝反转）、`EROS MONO`（硬朗街拍黑白）、`CHROMA+`（高饱和风光反转）。

![Xp3 EROS 7 档原创无商标副屏胶片盒预览](assets/previews/eros_7_filmboxes_preview.jpg)

免重编译打包 SD 动态胶片包（推荐）：

```sh
python tools/lut_companion.py pack-look my_look.cube \
  --slot 8 \
  --out LOOK_08.BIN \
  --name "CUSTOM 08" \
  --tag "CM08" \
  --lines "自定义胶片说明第一行" "自定义胶片说明第二行" "建议白平衡与曝光提示"
```

将生成的 `LOOK_08.BIN` 放入 SD 卡根目录 `XP3LOOK\` 文件夹（即 `XP3LOOK\LOOK_08.BIN`）即可开机自动挂载；构建期替换内置 7 槽亦可参考 [examples/looks_template.json](examples/looks_template.json)（`--extra-luts-json`，切勿提交私人或商业 `.cube`）。

#### 进阶指引：外部开源物理胶片模拟（零分发风险）

如需自行生成更贴近卤化银曲线的 `.cube`，可在**仓库目录外**运行独立开源工具（如 [`spektrafilm`](https://github.com/andreavolpato/spektrafilm)）导出 `16³` 或 `33³` `.cube`（构建脚本会自动重采样至 `16³` 12-bit），放入被 gitignore 忽略的 `inputs/luts/` 后通过 `--extra-luts-json` 本地使用。

> **协议边界：** 外部工具可能采用与本仓引导层（`GPL-2.0-only`）不同的协议（如 `GPL-3.0`）。本仓**不包含、不捆绑、不分发**其任何文件或输出；本地生成物仅限个人非商业自用。

---

## 功能实拍与引擎验证预览

> **透明标注：** 下方前 4 张本次大更预览图采用干净无字 AI 概念底图，**实际经由本仓 `tools/color_engine_v2.py` 与 Unicorn 实跑 Thumb-2 C 内核（`xpro3_grain.c` / `xpro3_film_strength.c`）渲染生成**，非相机实拍原片；光晕/漏光/画幅/印字继续保留原有机内实拍与像素验证图。

#### 0A. 色彩底层引擎 v2（7 档无商标重标定预设 · AI 底图 + 真实 LUT 直出）
![Xp3 EROS 色彩底层引擎 v2 7 档预设验证图](assets/previews/color_engine_v2_preview.jpg)

#### 0B. 更好的零网格光学银盐颗粒（真实 Thumb-2 内核输出 + 2D FFT + 高光纯净度）
![Xp3 EROS 零网格光学银盐颗粒内核实测图](assets/previews/silver_grain_zero_grid_preview.jpg)

#### 0C. 50%–150% 五档实时胶片浓度（真实 Thumb-2 内核输出 + 黑白零色偏）
![Xp3 EROS 50% 至 150% 胶片浓度内核实测图](assets/previews/film_strength_preview.jpg)

#### 0D. 16 槽动态架构与 `XP3LOOK` 免编译 SD 卡扩展（`28,672 B XLK1` + 真实背屏盒）
![Xp3 EROS 16 槽 XP3LOOK 动态架构预览](assets/previews/xp3look_16slot_preview.jpg)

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
