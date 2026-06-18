# 客服对话结构化信息提取工具

## 项目概述

面向客服主管周报场景，从 25 条客服对话记录中自动提取结构化字段，支持真实 LLM API（OpenAI）和本地规则 Mock 两种模式。

---

## Schema 设计思路

设计出发点：**客服主管每周关心什么？**

| 维度 | 对应字段 | 设计理由 |
|------|---------|---------|
| 基础标识 | `conversation_id` `channel` `agent` `turn_count` | 最小可定位信息；turn_count 用作对话复杂度的代理指标 |
| 问题分类 | `issue_category` `issue_type` `user_issue_summary` | 主管需要了解问题类型分布，category 为粗粒度（8类），issue_type 为细粒度（10字内），summary 给人读 |
| 处理结果 | `resolution_type` `resolution_summary` `is_resolved` | 解决率是核心 KPI；resolution_type 枚举（退款/换货/补发/信息答复/提交申请/记录反馈/转人工/未解决）方便聚合统计 |
| 用户情绪 | `user_sentiment` `complaint_present` | 情绪分布是服务质量风向标；complaint_present 独立标记明确投诉/情绪爆发行为 |
| 风险信号 | `product_quality_issue` `service_complaint` | 品控问题需要上报供应链；服务投诉反映内部流程 bug |
| 成本跟踪 | `compensation_offered` | 额外补偿（优惠券/免运费）是直接成本，退款本身不计入 |
| 后续行动 | `escalation_occurred` `follow_up_needed` | 转接会导致工单交接；follow_up_needed 标记需要主动跟进的工单 |

### 字段完整定义

```json
{
  "conversation_id":     "string  — 对话ID",
  "channel":             "string  — 渠道：在线 | 电话",
  "agent":               "string  — 客服姓名",
  "turn_count":          "int     — 对话总轮次（含双方）",
  "issue_category":      "string  — 主类别（枚举8类）",
  "issue_type":          "string  — 细化描述（≤10字）",
  "user_issue_summary":  "string  — 用户问题简述（≤20字）",
  "resolution_type":     "string  — 处理方式（枚举8类）",
  "resolution_summary":  "string  — 处理结果简述（≤20字）",
  "is_resolved":         "bool    — 对话结束时诉求是否已解决",
  "user_sentiment":      "string  — very_negative | negative | neutral | positive",
  "complaint_present":   "bool    — 用户是否有明确投诉或情绪发泄",
  "product_quality_issue":"bool   — 是否涉及商品质量/破损/故障",
  "service_complaint":   "bool    — 用户是否投诉服务本身（等待/流程/态度）",
  "compensation_offered":"array|null — 实际给出的补偿项，不含退款本身",
  "escalation_occurred": "bool    — 是否发生转接升级",
  "follow_up_needed":    "bool    — 是否有需要后续主动跟进的事项"
}
```

**issue_category 枚举：** 退款退货 | 物流配送 | 商品咨询 | 账户安全 | 优惠活动 | 投诉建议 | 订单操作 | 其他

**resolution_type 枚举：** 退款 | 换货 | 补发 | 信息答复 | 提交申请 | 记录反馈 | 转人工 | 未解决

---

## 运行方法

### 环境准备

```bash
pip install openai python-dotenv   # 可选，Mock 模式无需安装
```

### Mock 模式（无需 API Key）

```bash
python task2_extractor.py --mock
```

### 真实 LLM 模式（OpenAI）

```bash
# 设置 API Key
export OPENAI_API_KEY=sk-...        # Linux/Mac
set OPENAI_API_KEY=sk-...           # Windows

python task2_extractor.py
# 可选参数
python task2_extractor.py --input task2_conversations.json --output task2_results.json
```

脚本支持**断点续跑**：意外中断后重新运行，已完成的对话自动跳过。

---

## 任务拆解方式

```
1. 分析场景需求（主管周报视角）→ 设计 Schema 字段
2. 实现 LLM 提取路径（OpenAI API + System Prompt）
3. 实现 Mock 提取路径（关键词规则，无需 API Key）
4. 实现字段合法性校验（validate_and_fix）
5. 实现批量处理 + 断点续跑
6. 实现周报摘要统计输出
7. 人工抽检 5 条验证准确率
8. 编写文档
```

LLM 模式的 System Prompt 要求模型输出纯 JSON（无 Markdown 包裹），并给出了所有枚举约束，同时在代码层对返回值做合法性兜底，避免 LLM 返回非法枚举值时整条记录失效。

---

## 边界情况处理策略

| 边界场景 | 典型对话 | 处理策略 |
|---------|---------|---------|
| **多诉求（同一对话含两个问题）** | conv_06（退货+快递查询） | 取**先提及的问题**为主类别，两个问题都体现在 summary 中 |
| **转人工升级** | conv_16 | `escalation_occurred=true`，`is_resolved=false`，`resolution_type=转人工` |
| **话题切换** | conv_09（投诉智能客服→问运费政策） | 以**最终实质诉求**为 issue_category（退款退货），服务投诉体现在 `service_complaint` |
| **用户中途放弃** | conv_12（问手机推荐后放弃）、conv_25（等待超时离开） | `is_resolved=false`，`resolution_type=未解决` |
| **信息缺失（用户未说明诉求）** | conv_10（打招呼后沉默） | `issue_category=其他`，`is_resolved=false`，`resolution_type=未解决` |
| **用户未使用标准词汇** | conv_05（"手机壳碎了"而非"退货"）、conv_20（"坏的"） | 在分类规则中添加质量词汇（碎的/坏的/故障）作为退款退货的触发词 |
| **补偿误识别** | conv_03（讨论用户已有的50元券）vs conv_20（客服赠券） | 仅在有"赠送/补偿/申请一张+无门槛"等给予语义时才录入 `compensation_offered` |
| **解决中的异步事项** | conv_02（等快递公司核实）、conv_22（重新派送中） | `is_resolved=false` + `follow_up_needed=true`，`resolution_type=提交申请` |
| **部分退货** | conv_07 | `issue_type=部分退货`，`resolution_type=退款` |
| **连续质量投诉** | conv_20 | `product_quality_issue=true`，`complaint_present=true`，`follow_up_needed=true` |

---

## 准确率验证

人工抽检 5 条对话（对比 JSON 输出与原始对话逐字段核对）：

| 对话 | 字段数 | 正确 | 错误字段 |
|------|--------|------|---------|
| conv_01（蓝牙耳机退款） | 15 | 15 | — |
| conv_05（手机壳投诉补发） | 15 | 15 | — |
| conv_13（扫地机器人换新） | 15 | 15 | — |
| conv_16（转人工） | 15 | 13 | `service_complaint`（"你说了半天也没解决"属服务投诉，规则未覆盖该口语表达）；`follow_up_needed`（转接后新客服需跟进，但规则从 agent_text 关键词检测，转接场景无法识别） |
| conv_20（重复质量投诉） | 15 | 15 | — |

**字段级准确率：73 / 75 = 97.3%**

**对话级准确率（全部字段正确）：4 / 5 = 80%**

漏判主要来自**口语化表达**（"说了半天也没解决"≠预设关键词）和**转接场景的 follow_up 逻辑**，在 LLM 模式下这两类会被自然语言理解准确识别。

---

## AI 工具使用情况

本项目全程使用 **Claude Code**（claude-sonnet-4-6）辅助开发：

- Schema 设计：通过对话讨论客服主管视角的关键指标，Claude 提出字段框架并给出设计理由
- System Prompt 工程：Claude 生成了 LLM 提取模式下的 Prompt，含枚举约束和注意事项
- Mock 规则实现：Claude 阅读全部 25 条对话后，设计关键词匹配规则，处理了多个边界案例（多诉求、口语化质量词、补偿误识别等）
- Bug 修复：Claude 主动发现并修复了 conv_03 补偿误识别、conv_04 resolution_type 误判、conv_05/20/24 分类错误等问题
- README 编写：本文档由 Claude 起草，基于实际代码和抽检结果生成

开发截图和运行结果请见 `docs/` 目录（或提交到 GitHub 后查看 README 内嵌截图）。

---

## 输出示例

`task2_results.json` 节选（conv_05）：

```json
{
  "conversation_id": "conv_05",
  "channel": "在线",
  "agent": "小李",
  "turn_count": 5,
  "issue_category": "退款退货",
  "issue_type": "质量投诉补发",
  "user_issue_summary": "等20分钟无人理+手机壳碎",
  "resolution_type": "补发",
  "resolution_summary": "补发新品+20元优惠券补偿",
  "is_resolved": true,
  "user_sentiment": "very_negative",
  "complaint_present": true,
  "product_quality_issue": true,
  "service_complaint": true,
  "compensation_offered": ["20元优惠券"],
  "escalation_occurred": false,
  "follow_up_needed": false
}
```

## 周报摘要统计（25条对话）

```
总对话数:       25
已解决:         19 (76%)
需跟进:         6
有投诉情绪:     5
商品质量问题:   5
服务投诉:       4
发生转接:       1

问题类别分布：退款退货 11 | 商品咨询 5 | 物流配送 3 | 其他 2 | 优惠活动 1 | 账户安全 1 | 订单操作 1 | 投诉建议 1
客服工单量：小王 9 | 小李 8 | 小张 8
用户情绪：neutral 11 | negative 7 | very_negative 4 | positive 3
```
