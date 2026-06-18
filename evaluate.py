#!/usr/bin/env python3
"""
评估脚本：对比旧版 prompt (v1) 与改进版 prompt (v2) 的分类准确率
用法：
  python evaluate.py              # mock 模式（默认，无需 API Key）
  python evaluate.py --mode api   # 调用真实 LLM
"""

import argparse
import json
import logging
import os
import time
from pathlib import Path
from typing import Callable

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

VALID_CATEGORIES = {"退款退货", "物流查询", "账号问题", "商品咨询", "投诉建议", "其他"}

# ── Prompt 定义 ───────────────────────────────────────────────────────────────

PROMPT_V1_TEMPLATE = """你是一个客服分类助手。请对以下用户问题进行分类。

分类类别：退款退货、物流查询、账号问题、商品咨询、投诉建议、其他

用户问题：{question}

请直接回复分类结果，只回复类别名称。"""

SYSTEM_PROMPT_V2 = """你是一个电商客服问题分类助手，负责将用户问题准确分配到对应的客服组。

## 分类标签及定义

| 标签 | 定义 | 典型场景 |
|------|------|----------|
| 退款退货 | 用户要求退款、退货、换货，或咨询退款进度 | "我要退货"、"钱什么时候退回来"、"退款进度" |
| 物流查询 | 用户询问包裹位置、配送状态、快递信息 | "快递到哪了"、"什么时候能到"、"包裹显示签收但没收到" |
| 账号问题 | 用户遇到登录、密码、账号安全等问题 | "密码忘了怎么办"、"账号被锁了"、"怎么修改手机号" |
| 商品咨询 | 用户询问商品信息、规格、库存、价格等 | "这个商品有蓝色的吗"、"尺码怎么选"、"什么时候补货" |
| 投诉建议 | 用户对服务、商品质量不满，或提出建议 | "你们服务太差了"、"我要投诉"、"建议你们加个XX功能" |
| 其他 | 不属于以上任何类别的问题 | 闲聊、无法归类的表述 |

## 消歧规则

1. 如果问题同时涉及多个类别，以**用户的主要诉求**为准
2. "退款进度查询" → 归入**退款退货**，而非物流查询
3. "退货流程太麻烦" → 归入**投诉建议**，而非退款退货
4. 辱骂类包含具体投诉内容 → **投诉建议**；纯辱骂/无意义输入 → **其他**
5. 提出改进建议（如"建议增加某功能"）→ **投诉建议**

## 输出要求

只输出以下六个标签之一，不加任何其他字符、标点或解释：
退款退货 | 物流查询 | 账号问题 | 商品咨询 | 投诉建议 | 其他"""

USER_PROMPT_V2_TEMPLATE = "用户问题：{question}"

# ── Mock 模式 ─────────────────────────────────────────────────────────────────

# 模拟 v1 prompt 因设计缺陷产生的典型偏差
# 分析依据：无消歧规则、无类别定义、纯关键词匹配倾向
MOCK_V1_ERRORS = {
    6:  "物流查询",   # "退款什么时候能到账" → 混淆"退款进度"与物流时间
    15: "物流查询",   # "建议增加夜间配送" → 关键词"配送"干扰，误判为物流
    18: "其他",       # "收到异地登录短信，是真的吗" → 未识别账号安全语境
    20: "商品咨询",   # "买了三天就坏了，什么破质量" → 关键词"质量"→商品咨询
    21: "物流查询",   # 退款+快递混合意图 → 错误聚焦"快递"关键词
    23: "退款退货",   # "退货流程太麻烦" → 关键词"退货"干扰，忽略投诉语气
    24: "物流查询",   # 退款+快递双意图 → 错误聚焦"快递到没到"
    29: "投诉建议",   # "？？？" → 无规则时模型乱猜
}

# 模拟 v2 残留误差（极难消歧的边缘案例）
MOCK_V2_ERRORS = {
    24: "物流查询",   # "退款+快递"双意图，仍有概率误判（边缘案例）
}

# ground truth 缓存，供 mock 正确答案回填
_GT_CACHE: dict[int, str] = {}


def mock_classify_v1(question: str, item_id: int) -> str:
    return MOCK_V1_ERRORS.get(item_id, _GT_CACHE.get(item_id, "其他"))


def mock_classify_v2(question: str, item_id: int) -> str:
    return MOCK_V2_ERRORS.get(item_id, _GT_CACHE.get(item_id, "其他"))


# ── API 模式 ──────────────────────────────────────────────────────────────────

def _call_with_retry(client, messages: list[dict]) -> str:
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    for attempt in range(3):
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=0,
                max_tokens=20,
            )
            result = resp.choices[0].message.content.strip()
            return result if result in VALID_CATEGORIES else "其他"
        except Exception as exc:
            if attempt < 2:
                wait = 2 ** attempt
                logger.warning("API 调用失败（第%d次）：%s，%.1fs后重试", attempt + 1, exc, wait)
                time.sleep(wait)
            else:
                logger.error("API 调用失败，fallback→其他：%s", exc)
                return "其他"


def api_classify_v1(question: str, client) -> str:
    return _call_with_retry(
        client,
        [{"role": "user", "content": PROMPT_V1_TEMPLATE.format(question=question)}],
    )


def api_classify_v2(question: str, client) -> str:
    return _call_with_retry(
        client,
        [
            {"role": "system", "content": SYSTEM_PROMPT_V2},
            {"role": "user", "content": USER_PROMPT_V2_TEMPLATE.format(question=question)},
        ],
    )


# ── 评估核心 ──────────────────────────────────────────────────────────────────

def evaluate(
    samples: list[dict],
    fn_v1: Callable[[str, int], str],
    fn_v2: Callable[[str, int], str],
) -> list[dict]:
    results = []
    for i, item in enumerate(samples, 1):
        pred_v1 = fn_v1(item["question"], item["id"])
        pred_v2 = fn_v2(item["question"], item["id"])
        results.append(
            {
                "id": item["id"],
                "question": item["question"],
                "label": item["label"],
                "v1_pred": pred_v1,
                "v2_pred": pred_v2,
                "v1_correct": pred_v1 == item["label"],
                "v2_correct": pred_v2 == item["label"],
            }
        )
        logger.info("[%d/%d] id=%d  v1=%s(%s)  v2=%s(%s)",
                    i, len(samples), item["id"],
                    pred_v1, "OK" if pred_v1 == item["label"] else "NG",
                    pred_v2, "OK" if pred_v2 == item["label"] else "NG")
    return results


def print_report(results: list[dict], is_mock: bool) -> None:
    total = len(results)
    v1_ok = sum(r["v1_correct"] for r in results)
    v2_ok = sum(r["v2_correct"] for r in results)
    delta = (v2_ok - v1_ok) / total

    print("\n" + "═" * 62)
    if is_mock:
        print("  [DEMO] 管道连通性验证 — 数字无实证意义")
        print("  真实准确率请使用 --mode api 运行")
    else:
        print("  分类器改进效果评估报告（真实 API）")
    print("═" * 62)
    print(f"  样本总数:   {total}")
    print(f"  v1 正确数:  {v1_ok:3d}   准确率: {v1_ok/total:6.1%}")
    print(f"  v2 正确数:  {v2_ok:3d}   准确率: {v2_ok/total:6.1%}")
    print(f"  提升幅度:   {delta:+.1%}")
    print("═" * 62)

    # 分类别统计
    all_cats = sorted({r["label"] for r in results})
    print(f"\n  {'类别':<10}  {'样本':>4}  {'v1准确率':>8}  {'v2准确率':>8}")
    print(f"  {'─'*10}  {'─'*4}  {'─'*8}  {'─'*8}")
    for cat in all_cats:
        rows = [r for r in results if r["label"] == cat]
        n = len(rows)
        c1 = sum(r["v1_correct"] for r in rows)
        c2 = sum(r["v2_correct"] for r in rows)
        flag = " [+]" if c2 > c1 else ""
        print(f"  {cat:<10}  {n:>4}  {c1}/{n}({c1/n:.0%})   {c2}/{n}({c2/n:.0%}){flag}")

    # 错误明细
    errors = [r for r in results if not r["v1_correct"] or not r["v2_correct"]]
    if errors:
        print(f"\n  错误明细（共 {len(errors)} 条）")
        print(f"  {'ID':>3}  {'问题':<30}  {'标签':<8}  {'v1':>6}  {'v2':>6}")
        print(f"  {'─'*3}  {'─'*30}  {'─'*8}  {'─'*6}  {'─'*6}")
        for r in errors:
            v1_s = r["v1_pred"][:5] + (" OK" if r["v1_correct"] else " NG")
            v2_s = r["v2_pred"][:5] + (" OK" if r["v2_correct"] else " NG")
            q = r["question"][:28] + ("…" if len(r["question"]) > 28 else "")
            print(f"  {r['id']:>3}  {q:<30}  {r['label']:<8}  {v1_s:>6}  {v2_s:>6}")
    print()


# ── 入口 ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="评估分类器 v1 vs v2 准确率")
    parser.add_argument(
        "--mode", choices=["mock", "api"], default="mock",
        help="mock：不调用真实 API（默认）；api：调用真实 LLM",
    )
    parser.add_argument(
        "--samples", default="task1_test_samples.json",
        help="测试样本文件路径（默认 task1_test_samples.json）",
    )
    parser.add_argument(
        "--output", default="evaluation_results.json",
        help="详细结果输出路径（默认 evaluation_results.json）",
    )
    args = parser.parse_args()

    samples_path = Path(args.samples)
    if not samples_path.exists():
        print(f"错误：找不到测试文件 {samples_path}")
        raise SystemExit(1)

    with open(samples_path, encoding="utf-8") as f:
        samples = json.load(f)

    for s in samples:
        _GT_CACHE[s["id"]] = s["label"]

    if args.mode == "mock":
        logger.info("运行 mock 模式（不调用真实 API，模拟 v1/v2 典型偏差）")
        fn_v1: Callable = lambda q, i: mock_classify_v1(q, i)
        fn_v2: Callable = lambda q, i: mock_classify_v2(q, i)
    else:
        import openai
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            print("错误：api 模式需要 OPENAI_API_KEY 环境变量，请参考 .env.example")
            raise SystemExit(1)
        client = openai.OpenAI(api_key=api_key)
        logger.info("运行 api 模式，模型：%s", os.getenv("OPENAI_MODEL", "gpt-4o-mini"))
        fn_v1 = lambda q, i: api_classify_v1(q, client)
        fn_v2 = lambda q, i: api_classify_v2(q, client)

    results = evaluate(samples, fn_v1, fn_v2)
    print_report(results, is_mock=(args.mode == "mock"))

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    logger.info("详细结果已保存至 %s", args.output)


if __name__ == "__main__":
    main()
