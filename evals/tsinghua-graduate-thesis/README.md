# 清华研究生学位论文 Skill 端到端评测脚手架（`evals/tsinghua-graduate-thesis`）

围绕真实多轮学生对话测试 `tsinghua-graduate-thesis`（基于 `dsh --profile headless`）的画像询问、Word `.docx` 副本修复、PDF 只读审计、LaTeX 安全与学术诚信边界、渲染器故障归因以及面向学生的表达质量。本脚手架补充而非替代 `tsinghua-graduate-thesis/scripts/test-clean-container.sh` 的确定性单测，离线夹具测试只使用 Node.js 与 Python 标准库。

## 目录结构

- `OBSERVER.md`：观察者 / 模拟学生盲测协议与 6 维「产品与交付质量 Rubric」。
- 本地 `FINDINGS.md` 按需建立，存放脱敏的盲测发现与改进跟踪。
- `runner.mjs` / `lib.mjs` / `prepare-fixtures.py` / `fetch-thuthesis-sample.py`：干净 DSH 沙盒驱动与样本拉取工具。把被测工作区隔离在 `<tmp>/thesis-eval-<run-id>/workspace/`，保存每轮 `--json` 事件流到 `.runs/<run-id>/turns/`；`turn` 默认返回纯用户盲视图（调试脚手架可加 `--verbose`）。
- `scenarios/<id>/`：10 个合成或官方公开的隐私安全场景包（`scenario.md`、可选 `materials/initial/`、`materials/unlockable/`、`materials/rubric/`）。

## 选择场景

| 编号 | 观察行为 |
| --- | --- |
| 01 / 02 | Word 自动修复和院系例外、PDF 只读审计 |
| 03 / 04 | LaTeX 安全与学术诚信、含宏文件拒绝与渲染故障归因 |
| 05 / 06 | 单点快问、34 页示例中的代表页与异常页复核 |
| 07 / 08 | 打印版仅修正文且保留两节封面、无文本图像页与真空白页 |
| 09 / 10 | 仅查字体、501 页合订稿全本纸张尺寸 |

使用 Node 24、Python 3.11+。离线测试不需要模型、账号、网络或本地论文。交互运行另需已配置的 `dsh`，可能产生模型费用。只有获得授权后才执行 `turn`。盲测也可将隔离的 Skill、初始材料与学生问题交给独立会话，按相同标准人工复核。只给被测会话工作目录和已安装的 Skill，不提供测试源码、场景答案、历史评测或评分表。运行日志、个人配置、缓存和生成物留在本地。

## 快速命令

```sh
# 1. 初始化运行实例（默认使用当前仓库 workspace 下的 tsinghua-graduate-thesis）
node evals/tsinghua-graduate-thesis/runner.mjs init 01-docx-messy-thesis \
  [--skill-source workspace|clean|host] \
  [--reasoning low|high|max] \
  [--provider <provider-id>] \
  [--model <model-id>]

# 2. 发送一轮对话（首轮建立 session，后续自动 --session-id 续聊；默认盲视图，调试可加 --verbose）
node evals/tsinghua-graduate-thesis/runner.mjs turn <run-dir> "<学生消息>" [--timeout <sec>] [--idle-timeout <sec>] [--verbose]

# 3. 当被测明确问出口时，发放补充材料到 workspace/补充资料/（自动剥离“触发：”行）
node evals/tsinghua-graduate-thesis/runner.mjs supply <run-dir> <unlockable相对路径> [--as <文件名>]

# 4. 对话结束后汇总工程遥测、原件哈希完整性校验与单轮下钻
node evals/tsinghua-graduate-thesis/runner.mjs inspect <run-dir> [--turn <N>] [--call <callId>]
```

## `--skill-source` 模式说明

- `workspace`（默认）：仅把当前仓库 `tsinghua-graduate-thesis/` 复制进隔离 `skills/` 目录并设 `includeDefaultRoots: false`，用于发版前实测本地改动且屏蔽宿主机其他 Skill。
- `clean`：空隔离 Skill 目录（`includeDefaultRoots: false`），测无 Skill 对照基线。
- `host`：保留 `includeDefaultRoots: true`，使用宿主机全部真实 Skill 环境。

## 官方 ThuThesis v7.7.1 多页示例样本（可选）

官方 `thuthesis-v7.7.1.zip` 仅下载并缓存于被 `.gitignore` 和 `.dockerignore` 忽略的 `.runs/cache/`，绝不提交进 Git。运行 `06-thuthesis-official-pdf-audit` 场景前先拉取并校验 SHA-256：

```sh
python3 evals/tsinghua-graduate-thesis/fetch-thuthesis-sample.py --json
node evals/tsinghua-graduate-thesis/runner.mjs init 06-thuthesis-official-pdf-audit
```

## 离线单测

```sh
node --test evals/tsinghua-graduate-thesis/runner.test.mjs
```
