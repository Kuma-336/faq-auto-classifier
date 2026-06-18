# 客服 FAQ 自动分类 — 改进版

## 1. Code Review：发现的问题

按严重程度排序：

### P0 — 严重

| # | 问题 | 位置 | 影响 |
|---|------|------|------|
| 1 | **API Key 硬编码在源码中** | `classifier.py` 第 11 行 | 代码一旦上传 Git / 分享即泄露，攻击者可盗用额度或关联账号 |
| 2 | **批处理完全无错误处理** | `batch_classify` 函数 | 任何 API 异常（网络抖动、rate limit、超时）会让整批次崩溃，已处理结果全部丢失 |

### P1 — 高

| # | 问题 | 位置 | 影响 |
|---|------|------|------|
| 3 | **无返回值合法性校验** | `classify_question` 返回处 | LLM 可能返回"退款"（非标准）、带标点、带解释文字，静默写入结果导致下游系统异常 |
| 4 | **无重试机制** | `classify_question` | OpenAI API 频繁返回 429/503，没有退避重试直接失败 |

### P2 — 中

| # | 问题 | 位置 | 影响 |
|---|------|------|------|
| 5 | **Prompt 缺少 system role** | prompt 设计 | 角色约束弱，模型更容易偏离分类任务 |
| 6 | **Prompt 未注入分类定义和消歧规则** | prompt 设计 | 歧义场景（退款进度混入物流、多意图）准确率明显下降 |

---

## 2. Prompt 改进

详见 `prompt_v2.md`。核心改动：

- 拆分 **system / user** 双层消息，稳定角色定义
- 注入每个标签的**定义 + 典型场景**，消除语义边界模糊
- 5 条**消歧规则**覆盖高频混淆场景
- 枚举全部合法输出值，配合 `max_tokens=20` 强制格式

---

## 3. 评估结果

**mock 模式不产生有效准确率数据。**

mock 模式的错误分布是手工预设的，用它跑出的准确率数字是自我印证，没有实证意义，不应作为结论引用。

真实准确率需使用 `--mode api` 调用 LLM 获得：

```bash
python evaluate.py --mode api
```

mock 模式仅用于验证评估管道本身（文件读取、结果写入、报告格式）能正常运行。

---

## 4. 工程化改进清单

| 改进项 | 实现位置 | 说明 |
|--------|----------|------|
| ✅ API Key 安全化 | `.env` + `os.getenv` | Key 存环境变量，源码零硬编码，`.gitignore` 排除 `.env` |
| ✅ 错误处理 + 指数退避重试 | `classify_question` | 最多 3 次，等待 1s/2s/4s |
| ✅ 返回值校验 + fallback | `classify_question` | 非合法类别自动 fallback 到"其他"并记录 warning |
| ✅ 断点续跑 | `batch_classify` | 每条处理后立即落盘，重启后跳过已完成条目 |
| ✅ 结构化日志 | 全局 `logging` | 替代裸 `print`，支持日志级别和时间戳 |

---

## 5. 如何运行

### 环境准备

```bash
pip install openai python-dotenv
```

### 配置 API Key（真实 API 模式需要）

```bash
cp .env.example .env
# 编辑 .env，填入 OPENAI_API_KEY=sk-...
```

### 运行评估（mock 模式，无需 API Key）

```bash
python evaluate.py
```

### 运行评估（真实 API）

```bash
python evaluate.py --mode api
```

### 批量分类（改进版，需要 API Key）

```bash
python classifier_improved.py task1_test_samples.json output.json
```

### 参数说明

```
evaluate.py
  --mode    mock（默认）| api
  --samples 测试文件路径（默认 task1_test_samples.json）
  --output  结果输出路径（默认 evaluation_results.json）
```

---

## 6. AI 工具使用情况

本次开发全程使用 **Claude Code（claude-sonnet-4-6）** 辅助：

| 环节 | AI 参与内容 |
|------|------------|
| Code Review | 分析原始脚本的安全漏洞、工程质量和 prompt 设计问题 |
| Prompt 改进 | 参考 `categories.md` 的消歧规则，重新设计 v2 prompt 结构 |
| 代码实现 | 生成 `classifier_improved.py`、`evaluate.py` 框架代码 |
| 评估设计 | 基于 prompt 缺陷分析设计 mock 偏差场景 |
| 文档 | 生成本 README 和 `prompt_v2.md` |

所有代码和文档经过人工审查，mock 错误场景基于对原版 prompt 缺陷的真实分析推导，非随机设定。

---

## 7. 文件说明

```
ai_testing/
├── task1_classifier (1).py    # 原始脚本（未修改，保留对比）
├── classifier_improved.py     # 改进版分类器
├── evaluate.py                # 评估脚本（mock + api 两种模式）
├── prompt_v2.md               # 新 prompt 设计说明
├── task1_test_samples.json    # 30 条标注测试样本
├── task1_categories.md        # 分类标签定义（原始）
├── task1_prompt.md            # 原始 prompt（原始）
├── .env.example               # API Key 配置示例
├── .gitignore                 # 排除 .env 和结果文件
└── README.md                  # 本文件
```
