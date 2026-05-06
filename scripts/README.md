# scripts/ — SPEC 守门脚本集

本目录承载 Harness Engineering 管线的三个**契约守门**脚本，目标是把上一轮建立的
"Schema + SSOT"约束从"文档规则"变成"CI 可执行的阻断器"。

| 脚本 | 作用 | 典型触发点 | 失败退出码 |
|---|---|---|---|
| `validate_spec.py` | 校验 `spec.md` 中 `contract:` 块的结构与错误码引用 | **G1_Plan 出口** / PR CI | 1 |
| `sync_error_table.py` | 用 SSOT 渲染样例文档 §6.3 错误码表 | 修改 `config/error_codes.yaml` 后 / PR CI | 1 |
| `gen_i18n.py` | 从 SSOT 生成前端 i18n 骨架 | SSOT 变更 / 前端构建前 | 1 |

所有脚本退出码：`0` 通过、`1` 违规阻断、`2` 环境 / 参数错误。

---

## 一次性环境准备

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r scripts/requirements.txt
```

要求：Python ≥ 3.10（`dataclasses / match 语法` + `Path.is_relative_to`）。
仓库 CI 建议固定 Python 3.12。

---

## 常用命令

```bash
# 1) 校验样例 SPEC（开发期自检）
python scripts/validate_spec.py docs/samples/spec-sample-taskflow.md

# 2) 校验真实产出（G1_Plan 出口典型用法）
python scripts/validate_spec.py artifacts/<task_id>/spec.md

# 3) 同步错误码表回文档（修改 SSOT 后必跑）
python scripts/sync_error_table.py

# 4) 生成前端 i18n（修改 SSOT 后必跑）
python scripts/gen_i18n.py

# 5) 或用 Makefile 一键全跑
make sync         # 生成/写入
make check        # CI 模式，只读 + diff 检测
```

---

## CI 接入范例（GitHub Actions 片段）

```yaml
- name: Install deps
  run: pip install -r scripts/requirements.txt

- name: Validate SPEC artifacts
  run: |
    for f in $(git ls-files 'artifacts/*/spec.md' docs/samples/spec-sample-taskflow.md); do
      python scripts/validate_spec.py "$f"
    done

- name: Check error table drift
  run: |
    python scripts/sync_error_table.py --check

- name: Check i18n drift
  run: |
    python scripts/gen_i18n.py --check
```

任一步骤失败 → PR 阻断。

---

## 与管线阶段的对齐

```
Intake ─► Architect ─► [G1_Plan 出口]
                          │
                          ├─ validate_spec.py   ← 阻断 SPEC 结构 / 错误码引用
                          ▼
                 Generator / TestAgent / DBAgent
                          │
                          ├─ sync_error_table.py ← 阻断文档漂移
                          ├─ gen_i18n.py         ← 阻断前后端文案漂移
                          ▼
                     G2_Impl / G3_Verify
```

> **单向真相流动**：修改错误码必须先改 `config/error_codes.yaml`（SSOT），
> 再运行本目录脚本回灌文档与前端，反向路径（改文档 / 改 JSON）都会被 CI 拒绝。
