# Backlog —— 后续技术债 / 改进项

本文件登记**已识别但当前迭代不实施**的改进项，避免遗忘。
新增条目时请遵循下表结构，已完成的请挪到末尾"已结清"段。

---

## 待办项

### BACKLOG-001：CodeReviewer 加强

**背景**

在 2026-05 排查的某次失败中（artifacts/019e456f-aea0-7f47-bde8-175488a59224），
CodeReviewer 给出了 PASS 评审但代码里同时存在多个隐患：
- ADMIN_TOKEN 默认值硬编码
- 测试根本没真跑过
- 与 spec.md 中 contract 块的 output 字段命名不完全一致

而下游 SecurityReviewer 才检出问题、QA 才暴露 import 报错——形成
"CodeReviewer 假评审" 印象。

虽然事后调查表明本次失败的**直接根因**不是 CodeReviewer（真正的根因是
src/ 被 rewind 清掉但 review_report.md 没清，形成"审计断层"，已由
commit 1971f95 修复），但 CodeReviewer 的**判定门槛过低**仍然是一个
独立的风险点。

**改进点（建议拆 3~4 个 commit 实施）**

1. **AST 级合约验证**：CodeReviewer 不仅看 LLM 输出，还要本地用 ast 模块
   解析 src/*.py：
   - 验证 spec 里每个 FR 的 `endpoint` 末段都能找到同名函数/方法
   - 验证函数签名与 `input` / `output` 字段名一致
   - 不一致即降 verdict=FAIL，无论 LLM 怎么说

2. **import 可执行性自检**：在 task_dir 沙箱里 `python -c "import xxx"`
   每个 src 模块；若有 ImportError / SyntaxError，verdict=FAIL。
   注意：已与 C4 的 sandbox conftest sys.path 配置兼容。

3. **硬编码扫描**：用正则 + 关键词列表扫描 src/ 是否含：
   - 形如 `TOKEN = "xxx"` / `KEY = "xxx"` 的字面量赋值
   - 内置 SQL 字符串拼接（潜在注入）
   - 写死的 `http://` URL（应来自 config）
   命中即降 verdict=FAIL，并具体列出文件:行号。

4. **PASS 裁决门槛提升**：默认要求"AST 通过 + import 通过 + 硬编码扫描通过 +
   LLM 评审 PASS"四个条件全成立才裁 PASS；任一不通过都 FAIL。
   通过 contract 字段 `cr_strict_mode: true` 控制（默认 true，旧任务可关）。

**验收标准**

- 给 CodeReviewer 喂一个含硬编码 TOKEN 的 src，verdict=FAIL；
- 给一个 spec 字段名与代码不一致的 src，verdict=FAIL；
- 给一个 import 失败的 src，verdict=FAIL；
- 旧的 happy-path 测试仍能 PASS。

**预计工作量**：1.5 天（含测试）。

---

## 已结清

（暂无）
