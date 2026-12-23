## Pull Request Checklist / 合并前合规自检

请在提交 PR 前逐项确认（未通过将无法合并）：

- [ ] **零原厂与商业资产**：未包含任何厂商固件（`FWUP*.DAT`）、ROM/RAM 转储、预编译 `FFINIT.BIN` / `FFBOOT.BIN`、密钥或商业 `.cube` LUT。
- [ ] **零第三方商标与隐私泄漏**：所有代码、注释、预览图不含未授权第三方商标、本机用户名路径或图片 EXIF/XMP 元数据。
- [ ] **GPL-2.0 边界隔离**：原创脚本不以进程内 `import` 方式耦合 `GPL-2.0-only` 模块（继续遵循 `subprocess` 隔离原则）。
- [ ] **自动化验证通过**：
  - [ ] `python tests/repo_clean_check.py` 全量通过
  - [ ] `python tests/verify_unicorn.py --build-dir build/sd` 21/21 全量通过
  - [ ] `python tools/recipe_io.py test --out-dir build/sd` 通过
