#!/usr/bin/env python3
"""
客服 FAQ 自动分类脚本 — 改进版
修复：API Key 安全化、错误处理+重试、返回值校验、断点续跑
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

VALID_CATEGORIES = {"退款退货", "物流查询", "账号问题", "商品咨询", "投诉建议", "其他"}
MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

SYSTEM_PROMPT = """你是一个电商客服问题分类助手，负责将用户问题准确分配到对应的客服组。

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


def classify_question(question: str, client) -> str:
    """对单条问题分类，含指数退避重试和返回值合法性校验"""
    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=MODEL,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": f"用户问题：{question}"},
                ],
                temperature=0,
                max_tokens=20,
            )
            result = response.choices[0].message.content.strip()
            if result in VALID_CATEGORIES:
                return result
            logger.warning("非法返回值 %r，问题：%.30s，fallback→其他", result, question)
            return "其他"
        except Exception as exc:
            wait = 2 ** attempt
            if attempt < 2:
                logger.warning("第%d次调用失败：%s，%.1fs后重试", attempt + 1, exc, wait)
                time.sleep(wait)
            else:
                logger.error("问题「%.30s」分类失败，fallback→其他：%s", question, exc)
                return "其他"


def batch_classify(input_file: str, output_file: str):
    """批量分类，支持断点续跑（中断重启后跳过已处理条目）"""
    import openai

    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise EnvironmentError(
            "未设置 OPENAI_API_KEY 环境变量，请参考 .env.example 配置"
        )
    client = openai.OpenAI(api_key=api_key)

    with open(input_file, encoding="utf-8") as f:
        questions = json.load(f)

    out_path = Path(output_file)
    results: list[dict] = []
    done_ids: set[int] = set()

    if out_path.exists():
        with open(out_path, encoding="utf-8") as f:
            results = json.load(f)
        done_ids = {r["id"] for r in results}
        logger.info("续跑模式：已跳过 %d 条已处理记录", len(done_ids))

    for item in questions:
        if item["id"] in done_ids:
            continue

        category = classify_question(item["question"], client)
        results.append(
            {
                "id": item["id"],
                "question": item["question"],
                "predicted_category": category,
            }
        )

        # 每处理一条立即落盘，防止中断丢失进度
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)

        logger.info(
            "[%d/%d] %.25s → %s",
            len(results),
            len(questions),
            item["question"],
            category,
        )

    logger.info("分类完成，共处理 %d 条问题", len(results))


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 3:
        print("用法: python classifier_improved.py <输入文件> <输出文件>")
        sys.exit(1)

    batch_classify(sys.argv[1], sys.argv[2])
