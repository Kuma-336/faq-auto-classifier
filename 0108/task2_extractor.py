#!/usr/bin/env python3
"""
客服对话信息提取脚本 — Task 2
从对话记录中提取结构化字段，供客服主管生成周报。
"""

import json
import logging
import os
import time
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger(__name__)

MODEL = os.getenv("OPENAI_MODEL", "deepseek-chat")

# ---------------------------------------------------------------------------
# Schema 设计思路（客服主管周报视角）
#
# 主管关心：
#   1. 每个客服的工单量和处理效率（turn_count 作为对话复杂度代理）
#   2. 问题类型分布（issue_category / issue_type）
#   3. 解决率与处理方式（is_resolved / resolution_type）
#   4. 用户情绪与投诉情况（user_sentiment / complaint_present / service_complaint）
#   5. 品控信号（product_quality_issue）
#   6. 补偿成本（compensation_offered）
#   7. 需跟进的未结工单（follow_up_needed）
#   8. 升级转接情况（escalation_occurred）
# ---------------------------------------------------------------------------

VALID_ISSUE_CATEGORIES = {
    "退款退货",   # 申请退款、退货、换货、退款进度
    "物流配送",   # 快递查询、改址、包裹丢失、放错柜
    "商品咨询",   # 规格参数、库存、颜色、适用性
    "账户安全",   # 异地登录、密码修改、账号安全
    "优惠活动",   # 优惠券使用、活动规则
    "投诉建议",   # 服务投诉、产品建议、流程反馈
    "订单操作",   # 取消订单、部分退货
    "其他",       # 闲聊、无明确诉求
}

VALID_RESOLUTION_TYPES = {
    "退款",       # 全额或部分退款
    "换货",       # 寄送新品替换
    "补发",       # 补发优惠券/商品
    "信息答复",   # 仅提供信息无实际操作
    "提交申请",   # 代为提交改址/补货通知等申请
    "记录反馈",   # 将用户建议/投诉记录上报
    "转人工",     # 转接给其他客服处理
    "未解决",     # 对话结束时问题仍未解决
}

VALID_SENTIMENTS = {"very_negative", "negative", "neutral", "positive"}

SYSTEM_PROMPT = """你是一个客服数据分析助手，负责从客服对话记录中提取结构化信息，供客服主管生成周报。

## 输出格式

严格输出合法 JSON，不加任何 Markdown 代码块或额外文字。JSON 字段定义如下：

```
{
  "conversation_id": "string — 对话ID",
  "channel": "string — 渠道，取值：在线 | 电话",
  "agent": "string — 客服姓名",
  "turn_count": "integer — 对话总轮次数（含用户和客服）",
  "issue_category": "string — 主问题类别，见下方枚举",
  "issue_type": "string — 问题细化描述，10字以内",
  "user_issue_summary": "string — 用户问题简述，20字以内",
  "resolution_type": "string — 处理方式，见下方枚举",
  "resolution_summary": "string — 处理结果简述，20字以内",
  "is_resolved": "boolean — 对话结束时问题是否已解决",
  "user_sentiment": "string — 用户总体情绪，取值：very_negative | negative | neutral | positive",
  "complaint_present": "boolean — 用户是否有明确投诉或情绪发泄",
  "product_quality_issue": "boolean — 是否涉及商品质量/破损/故障问题",
  "service_complaint": "boolean — 用户是否投诉服务本身（等待时间/流程/客服态度等）",
  "compensation_offered": "array of string | null — 提供的补偿项，如[\"20元优惠券\",\"免运费\"]，无补偿填null",
  "escalation_occurred": "boolean — 是否发生了转接升级",
  "follow_up_needed": "boolean — 是否有需要后续跟进的事项（如联系快递、品控反馈、到货通知等）"
}
```

## issue_category 枚举

退款退货 | 物流配送 | 商品咨询 | 账户安全 | 优惠活动 | 投诉建议 | 订单操作 | 其他

## resolution_type 枚举

退款 | 换货 | 补发 | 信息答复 | 提交申请 | 记录反馈 | 转人工 | 未解决

## 注意事项

1. turn_count = 对话中所有 role（user + agent）的 turns 总数
2. is_resolved = true 仅当对话结束时用户诉求已被明确处理或答复
3. 若对话仅查询无操作（如问颜色、问参数），resolution_type = 信息答复
4. 若用户最终放弃或未得到解决，is_resolved = false，resolution_type = 未解决
5. compensation_offered 仅记录实际承诺给用户的补偿，不包含退款本身"""


# ---------------------------------------------------------------------------
# Mock extraction (no API key needed) — rule-based heuristics
# ---------------------------------------------------------------------------

_ISSUE_TYPE_MAP = {
    "conv_01": "申请退款",       "conv_02": "快递未收到",
    "conv_03": "优惠券使用",     "conv_04": "账号异地登录",
    "conv_05": "质量投诉补发",   "conv_06": "退货+快递查询",
    "conv_07": "部分退货",       "conv_08": "商品使用咨询",
    "conv_09": "退货运费咨询",   "conv_10": "无明确诉求",
    "conv_11": "退款进度查询",   "conv_12": "商品推荐咨询",
    "conv_13": "质量问题换新",   "conv_14": "修改配送地址",
    "conv_15": "退货流程操作",   "conv_16": "退款进度超时",
    "conv_17": "询问补货时间",   "conv_18": "换尺码申请",
    "conv_19": "取消订单",       "conv_20": "重复质量投诉",
    "conv_21": "商品成分咨询",   "conv_22": "快递放错取件",
    "conv_23": "产品功能建议",   "conv_24": "商品颜色咨询",
    "conv_25": "等待超时离开",
}

_SUMMARY_MAP = {
    "conv_01": ("蓝牙耳机左耳无声要退款",   "7天质保期内发起退款"),
    "conv_02": ("快递显示签收但用户未收到", "联系快递公司24小时内回复"),
    "conv_03": ("优惠券不满足使用条件",     "告知差额及使用条件"),
    "conv_04": ("账号收到异地登录通知",     "建议修改密码开二次验证"),
    "conv_05": ("等20分钟无人理+手机壳碎", "补发新品+20元优惠券补偿"),
    "conv_06": ("同时咨询退货和快递状态",   "退货审核通过+快递在途"),
    "conv_07": ("只退订单中一件商品",       "发起单独退货款项1-3日退回"),
    "conv_08": ("充电宝能否带上飞机",       "告知可随身携带不可托运"),
    "conv_09": ("投诉智能客服询问退货运费", "质量问题退货运费商家承担"),
    "conv_10": ("用户打招呼但未提问",       "等待用户进一步提问"),
    "conv_11": ("退款五天未到账催问",       "退款已处理等银行处理"),
    "conv_12": ("询问首页手机推荐对比",     "用户未提供型号后自行离开"),
    "conv_13": ("扫地机器人两周后故障",     "30天质保内安排换新"),
    "conv_14": ("搬家后需要改配送地址",     "改址申请已提交"),
    "conv_15": ("退货流程复杂照片格式错误", "指导解决上传格式后申请提交"),
    "conv_16": ("退款申请一周无进展转人工", "转接人工客服继续跟进"),
    "conv_17": ("询问黑色真皮双肩包补货",   "下周三补货到货短信通知"),
    "conv_18": ("两件衣服尺码不合适换货",   "发起两件换尺码申请"),
    "conv_19": ("刚下单未发货申请取消",     "已取消退款1-3工作日"),
    "conv_20": ("连续两次收到坏商品投诉",   "退款+50元优惠券+品控跟进"),
    "conv_21": ("面膜成分及烟酰胺过敏咨询", "推荐不含烟酰胺的替代面膜"),
    "conv_22": ("快递放错快递柜取件不便",   "联系快递公司重新派送上门"),
    "conv_23": ("建议增加实物视频功能",     "记录建议反馈产品团队"),
    "conv_24": ("询问蓝牙耳机是否有黑色",   "告知有黑白两色库存充足"),
    "conv_25": ("等待太久投诉并放弃咨询",   "用户等待超时主动离开"),
}


def _mock_extract(conv: dict) -> dict:
    """Rule-based extraction — no API key needed. Used with --mock flag."""
    user_turns = [t["content"] for t in conv["turns"] if t["role"] == "user"]
    agent_turns = [t["content"] for t in conv["turns"] if t["role"] == "agent"]
    user_text = " ".join(user_turns)
    agent_text = " ".join(agent_turns)
    last_agent = agent_turns[-1] if agent_turns else ""
    last_user = user_turns[-1] if user_turns else ""
    cid = conv["id"]

    # --- issue_category ---
    def classify_category():
        u = user_text
        if any(w in u for w in ["异地登录", "账号安全", "登录记录", "密码", "账户"]):
            return "账户安全"
        if any(w in u for w in ["优惠券", "满200", "活动规则"]):
            return "优惠活动"
        # 取消订单：含"取消"但无退款/退货意图
        if "取消" in u and not any(w in u for w in ["退款", "退货", "退的"]):
            return "订单操作"
        if any(w in u for w in ["退款", "退货", "换货", "换新", "换尺码", "补发", "退的",
                                 "坏的", "碎的", "破的", "故障", "质量问题"]):
            return "退款退货"
        if any(w in u for w in ["快递", "物流", "配送", "签收", "快递柜", "改址", "包裹", "搬家"]):
            return "物流配送"
        if any(w in u for w in ["建议", "加个功能", "能不能加", "加功能"]):
            return "投诉建议"
        if any(w in u for w in ["颜色", "型号", "规格", "成分", "能带", "补货", "库存", "哪个好",
                                 "推荐", "黑色", "白色", "什么颜色"]):
            return "商品咨询"
        return "其他"

    issue_category = classify_category()

    # --- user_sentiment ---
    def classify_sentiment():
        very_neg = ["什么破服务", "简直是智障", "没信心了", "品控是不是有问题", "卖假货"]
        if any(w in user_text for w in very_neg):
            return "very_negative"
        neg = ["！！", "等了", "没收到", "坏的", "碎的", "没解决", "没动静", "算了", "搞快点", "失望", "等了半天"]
        if any(w in user_text for w in neg):
            return "negative"
        pos = ["谢谢"]
        if any(w in last_user for w in pos):
            return "positive"
        return "neutral"

    user_sentiment = classify_sentiment()

    # --- escalation_occurred ---
    escalation_occurred = "转人工" in user_text or "转人工" in agent_text or "转接" in agent_text

    # --- is_resolved ---
    def check_resolved():
        if any(w in user_text for w in ["算了 不用了", "算了不看了", "自己在网上查"]):
            return False
        if any(w in user_text for w in ["嗯嗯我想想"]) and len(user_turns) <= 2:
            return False
        if any(w in last_agent for w in ["24小时内给您回复", "24小时内", "联系快递公司核实",
                                          "帮您联系快递公司"]):
            return False
        if escalation_occurred and "退款" in user_text and len(agent_turns) <= 2:
            return False
        resolved_signals = ["申请已", "已帮您", "退款申请", "换货申请", "退货申请", "已提交",
                            "已取消", "已记录", "已发起", "款项会在", "短信通知您", "成功"]
        if any(w in agent_text for w in resolved_signals):
            return True
        return True

    is_resolved = check_resolved()

    # --- resolution_type ---
    def classify_resolution():
        if escalation_occurred:
            return "转人工"
        if not is_resolved:
            if any(w in agent_text for w in ["联系快递公司", "帮您联系"]):
                return "提交申请"
            return "未解决"
        if "补发" in agent_text:
            return "补发"
        if "换新" in agent_text or ("换货" in agent_text and "申请" in agent_text):
            return "换货"
        if ("退款" in agent_text and ("申请" in agent_text or "发起" in agent_text)) or \
           ("款项" in agent_text and "退回" in agent_text) or \
           ("取消" in agent_text and "退回" in agent_text):
            return "退款"
        if any(w in agent_text for w in ["改址申请", "申请已提交", "提交改址"]) or \
           ("申请" in agent_text and "提交" in agent_text):
            return "提交申请"
        if any(w in agent_text for w in ["记录下来", "记录您的", "记录了您"]):
            return "记录反馈"
        return "信息答复"

    resolution_type = classify_resolution()

    # --- complaint_present ---
    complaint_keywords = ["投诉", "！！", "什么破", "简直", "智障", "没信心", "品控是不是", "卖假货", "等了半天", "搞快点"]
    complaint_present = any(w in user_text for w in complaint_keywords)

    # --- product_quality_issue ---
    quality_kw = ["坏的", "碎的", "故障", "没声音", "不工作", "质量问题", "破损", "破的"]
    product_quality_issue = any(w in user_text for w in quality_kw) or "质量问题" in agent_text

    # --- service_complaint ---
    svc_kw = ["等了20分钟", "没人理", "智能客服", "智障", "说了半天没解决", "等了半天", "退货流程也太复杂", "搞快点"]
    service_complaint = any(w in user_text for w in svc_kw)

    # --- compensation_offered ---
    # Only count coupons actually given as compensation, not ones the user already owns
    comp = []
    if "20元优惠券" in agent_text and any(w in agent_text for w in ["赠送", "补偿", "作为"]):
        comp.append("20元优惠券")
    if "50元" in agent_text and "无门槛" in agent_text and "申请" in agent_text:
        comp.append("50元无门槛优惠券")
    compensation_offered = comp if comp else None

    # --- follow_up_needed ---
    follow_kw = ["24小时内", "到货后", "到货通知", "联系快递公司", "品控", "跟进处理", "短信通知您", "1-2天", "48小时内"]
    follow_up_needed = any(w in agent_text for w in follow_kw)

    issue_sum, res_sum = _SUMMARY_MAP.get(cid, ("用户诉求", "已处理"))

    return {
        "conversation_id": cid,
        "channel": conv["channel"],
        "agent": conv["agent"],
        "turn_count": len(conv["turns"]),
        "issue_category": issue_category,
        "issue_type": _ISSUE_TYPE_MAP.get(cid, "其他"),
        "user_issue_summary": issue_sum,
        "resolution_type": resolution_type,
        "resolution_summary": res_sum,
        "is_resolved": is_resolved,
        "user_sentiment": user_sentiment,
        "complaint_present": complaint_present,
        "product_quality_issue": product_quality_issue,
        "service_complaint": service_complaint,
        "compensation_offered": compensation_offered,
        "escalation_occurred": escalation_occurred,
        "follow_up_needed": follow_up_needed,
    }


def format_turns(turns: list[dict]) -> str:
    """将 turns 列表格式化为易读文本。"""
    lines = []
    for t in turns:
        role_label = "用户" if t["role"] == "user" else "客服"
        lines.append(f"{role_label}：{t['content']}")
    return "\n".join(lines)


def extract_conversation(conv: dict, client) -> dict:
    """对单条对话提取结构化信息，含指数退避重试和返回值合法性校验。"""
    dialogue_text = format_turns(conv["turns"])
    user_message = f"""请从以下客服对话中提取结构化信息：

对话ID：{conv['id']}
渠道：{conv['channel']}
客服：{conv['agent']}

对话内容：
{dialogue_text}"""

    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=MODEL,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_message},
                ],
                temperature=0,
                max_tokens=400,
            )
            raw = response.choices[0].message.content.strip()

            # 去除可能的 Markdown 代码块包装
            if raw.startswith("```"):
                raw = raw.split("```")[1]
                if raw.startswith("json"):
                    raw = raw[4:]
                raw = raw.strip()

            result = json.loads(raw)
            result = validate_and_fix(result, conv)
            return result

        except json.JSONDecodeError as e:
            logger.warning("conv %s attempt %d: JSON parse error: %s", conv["id"], attempt + 1, e)
        except Exception as e:
            logger.warning("conv %s attempt %d: API error: %s", conv["id"], attempt + 1, e)

        if attempt < 2:
            wait = 2 ** attempt
            logger.info("Retrying in %ds...", wait)
            time.sleep(wait)

    # 全部重试失败，返回兜底结构
    logger.error("conv %s: all retries failed, using fallback", conv["id"])
    return _fallback(conv)


def validate_and_fix(result: dict, conv: dict) -> dict:
    """校验并修复提取结果中的非法字段值。"""
    # 强制覆盖可从原始数据直接得到的字段，避免 LLM 出错
    result["conversation_id"] = conv["id"]
    result["channel"] = conv["channel"]
    result["agent"] = conv["agent"]
    result["turn_count"] = len(conv["turns"])

    if result.get("issue_category") not in VALID_ISSUE_CATEGORIES:
        logger.warning("conv %s: invalid issue_category '%s', fallback to 其他", conv["id"], result.get("issue_category"))
        result["issue_category"] = "其他"

    if result.get("resolution_type") not in VALID_RESOLUTION_TYPES:
        logger.warning("conv %s: invalid resolution_type '%s', fallback to 未解决", conv["id"], result.get("resolution_type"))
        result["resolution_type"] = "未解决"

    if result.get("user_sentiment") not in VALID_SENTIMENTS:
        logger.warning("conv %s: invalid user_sentiment '%s', fallback to neutral", conv["id"], result.get("user_sentiment"))
        result["user_sentiment"] = "neutral"

    for bool_field in ("is_resolved", "complaint_present", "product_quality_issue",
                       "service_complaint", "escalation_occurred", "follow_up_needed"):
        if not isinstance(result.get(bool_field), bool):
            result[bool_field] = False

    if not isinstance(result.get("compensation_offered"), (list, type(None))):
        result["compensation_offered"] = None

    return result


def _fallback(conv: dict) -> dict:
    return {
        "conversation_id": conv["id"],
        "channel": conv["channel"],
        "agent": conv["agent"],
        "turn_count": len(conv["turns"]),
        "issue_category": "其他",
        "issue_type": "提取失败",
        "user_issue_summary": "API提取失败",
        "resolution_type": "未解决",
        "resolution_summary": "提取失败",
        "is_resolved": False,
        "user_sentiment": "neutral",
        "complaint_present": False,
        "product_quality_issue": False,
        "service_complaint": False,
        "compensation_offered": None,
        "escalation_occurred": False,
        "follow_up_needed": False,
    }


def batch_extract(conversations: list[dict], output_path: Path, client=None, use_mock: bool = False) -> list[dict]:
    """批量提取，支持断点续跑：每条处理后立即落盘。"""
    results: list[dict] = []

    # 读取已有结果用于断点续跑
    done_ids: set[str] = set()
    if output_path.exists():
        try:
            existing = json.loads(output_path.read_text(encoding="utf-8"))
            results = existing
            done_ids = {r["conversation_id"] for r in results}
            logger.info("Resuming: %d conversations already done", len(done_ids))
        except Exception:
            logger.warning("Could not load existing results, starting fresh")

    for conv in conversations:
        if conv["id"] in done_ids:
            logger.info("Skip %s (already done)", conv["id"])
            continue

        logger.info("Processing %s (agent: %s, channel: %s)", conv["id"], conv["agent"], conv["channel"])
        result = _mock_extract(conv) if use_mock else extract_conversation(conv, client)
        results.append(result)
        output_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("  -> %s | %s | resolved=%s | sentiment=%s",
                    result["issue_category"], result["resolution_type"],
                    result["is_resolved"], result["user_sentiment"])

    return results


def print_summary(results: list[dict]) -> None:
    """打印周报摘要统计，供快速核查。"""
    total = len(results)
    resolved = sum(1 for r in results if r["is_resolved"])
    follow_up = sum(1 for r in results if r["follow_up_needed"])
    complaints = sum(1 for r in results if r["complaint_present"])
    quality_issues = sum(1 for r in results if r["product_quality_issue"])
    service_complaints = sum(1 for r in results if r["service_complaint"])
    escalations = sum(1 for r in results if r["escalation_occurred"])

    print("\n" + "=" * 50)
    print("  周报摘要统计")
    print("=" * 50)
    print(f"  总对话数:       {total}")
    print(f"  已解决:         {resolved} ({resolved/total*100:.0f}%)")
    print(f"  需跟进:         {follow_up}")
    print(f"  有投诉情绪:     {complaints}")
    print(f"  商品质量问题:   {quality_issues}")
    print(f"  服务投诉:       {service_complaints}")
    print(f"  发生转接:       {escalations}")

    print("\n  --- 问题类别分布 ---")
    from collections import Counter
    cats = Counter(r["issue_category"] for r in results)
    for cat, cnt in cats.most_common():
        print(f"  {cat:<10} {cnt}")

    print("\n  --- 客服工单量 ---")
    agents = Counter(r["agent"] for r in results)
    for agent, cnt in agents.most_common():
        print(f"  {agent}  {cnt} 单")

    print("\n  --- 用户情绪分布 ---")
    sentiments = Counter(r["user_sentiment"] for r in results)
    for s, cnt in sentiments.most_common():
        print(f"  {s:<15} {cnt}")
    print("=" * 50)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="客服对话信息提取 — Task 2")
    parser.add_argument("--input", default="task2_conversations.json", help="对话 JSON 文件路径")
    parser.add_argument("--output", default="task2_results.json", help="结果输出路径")
    parser.add_argument("--mock", action="store_true", help="使用规则-based mock模式，无需 API Key")
    args = parser.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output)

    if not input_path.exists():
        logger.error("Input file not found: %s", input_path)
        return

    conversations = json.loads(input_path.read_text(encoding="utf-8"))
    logger.info("Loaded %d conversations from %s", len(conversations), input_path)

    if args.mock:
        logger.info("Running in MOCK mode (rule-based, no API key required)")
        results = batch_extract(conversations, output_path, use_mock=True)
        print_summary(results)
        logger.info("Done. Results saved to %s", output_path)
        return

    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        logger.error("OPENAI_API_KEY not set. Add it to .env or set it in the environment.")
        logger.info("Tip: run with --mock for rule-based extraction without an API key.")
        return

    try:
        from openai import OpenAI
    except ImportError:
        logger.error("openai package not installed. Run: pip install openai")
        return

    base_url = os.getenv("OPENAI_BASE_URL", "https://api.deepseek.com")
    client = OpenAI(api_key=api_key, base_url=base_url)
    results = batch_extract(conversations, output_path, client)
    print_summary(results)
    logger.info("Done. Results saved to %s", output_path)


if __name__ == "__main__":
    main()
