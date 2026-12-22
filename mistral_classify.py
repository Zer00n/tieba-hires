# -*- coding: utf-8 -*-
"""
可选：用大模型 API 对正则/词典无法分类（"未知"）的标题做智能分类。

支持任何 OpenAI 兼容的 Chat Completions 服务（Mistral / 蚂蚁数科 DTMaaS /
DeepSeek / 智谱 / OpenAI 等），通过环境变量切换：

  LLM_API_BASE  接口地址（默认 Mistral）
  LLM_API_KEY   API 密钥（未设置时回退读 MISTRAL_API_KEY）
  LLM_MODEL     模型名

用法示例（Windows CMD）—— 蚂蚁数科 DTMaaS:
  set LLM_API_BASE=https://maas-api.antdigital.com/v1/chat/completions
  set LLM_API_KEY=sk-你的key
  set LLM_MODEL=deepseek-v3.2      （以控制台"模型广场"里的模型ID为准）
  python mistral_classify.py

用法示例 —— Mistral 官方:
  set MISTRAL_API_KEY=你的密钥
  python mistral_classify.py
"""
import json
import os
import sys
import time

import requests

from db import get_db

API_URL = os.environ.get(
    "LLM_API_BASE", "https://api.mistral.ai/v1/chat/completions"
).rstrip("/")
if not API_URL.endswith("/chat/completions"):
    API_URL += "/chat/completions"

API_KEY = os.environ.get("LLM_API_KEY") or os.environ.get("MISTRAL_API_KEY")
MODEL = os.environ.get("LLM_MODEL", "mistral-small-latest")
BATCH = 25

PROMPT = """你是音乐数据标注员。下面是百度贴吧 hires 吧（分享 Hi-Res 无损音乐为主）的帖子标题列表。
请判断每个标题主要讨论的歌手/音乐人，返回分类结果。

singer_type 取值: "男歌手" / "女歌手" / "组合" / "未知"
region 取值: "内地" / "港澳台" / "日韩" / "欧美" / "其他" / "未知"

规则:
- 组合、乐队、男团、女团一律归 "组合"
- 判断依据是标题中提到的歌手名或明显线索；完全无法判断才用 "未知"

只输出 JSON，格式:
{"results": [{"tid": 帖子ID, "singer_type": "...", "region": "..."}]}

标题列表:
{titles}
"""


def chunks(lst, n):
    for i in range(0, len(lst), n):
        yield lst[i:i + n]


def classify_batch(api_key, batch):
    payload = {
        "model": MODEL,
        "temperature": 0,
        "messages": [{
            "role": "user",
            "content": PROMPT.replace("{titles}", json.dumps(
                [{"tid": t, "title": title} for t, title in batch],
                ensure_ascii=False)),
        }],
    }
    # Mistral 支持 response_format；其他兼容服务不一定支持，带上失败时自动去掉重试
    for extra in ({"response_format": {"type": "json_object"}}, {}):
        try:
            resp = requests.post(
                API_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                json={**payload, **extra},
                timeout=120,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            start, end = content.find("{"), content.rfind("}")
            if start < 0 or end <= start:
                raise ValueError("返回内容里没有 JSON")
            return json.loads(content[start:end + 1]).get("results", [])
        except (requests.RequestException, KeyError, ValueError):
            continue
    raise RuntimeError("API 调用失败（检查地址/密钥/模型名是否正确）")


def main():
    if not API_KEY:
        sys.exit("请先设置环境变量 LLM_API_KEY（或 MISTRAL_API_KEY）")

    db = get_db()
    rows = db.execute(
        "SELECT tid, title FROM posts WHERE singer_type='未知' OR region='未知'"
    ).fetchall()
    if not rows:
        print("没有待智能分类的标题，全部已由词典/正则覆盖。")
        return
    print(f"接口: {API_URL}")
    print(f"模型: {MODEL}")
    print(f"共 {len(rows)} 条标题待智能分类，每批 {BATCH} 条")

    done = 0
    for batch in chunks(rows, BATCH):
        try:
            results = classify_batch(API_KEY, batch)
        except Exception as e:  # noqa: BLE001
            print(f"本批调用失败，跳过: {e}")
            continue
        for item in results:
            tid = item.get("tid")
            st = item.get("singer_type")
            rg = item.get("region")
            if tid is None:
                continue
            # 只填补仍为"未知"的字段，不覆盖已有分类
            db.execute(
                "UPDATE posts SET"
                " singer_type = CASE WHEN singer_type='未知' AND ? IN ('男歌手','女歌手','组合')"
                "   THEN ? ELSE singer_type END,"
                " region = CASE WHEN region='未知' AND ? IN ('内地','港澳台','日韩','欧美','其他')"
                "   THEN ? ELSE region END"
                " WHERE tid=?",
                (st, st, rg, rg, tid),
            )
        db.commit()
        done += len(batch)
        print(f"  进度 {done}/{len(rows)}")
        time.sleep(1)

    left = db.execute(
        "SELECT COUNT(*) FROM posts WHERE singer_type='未知' OR region='未知'"
    ).fetchone()[0]
    print(f"完成。剩余未知分类 {left} 条。可运行 python crawler.py --reclassify 用词典复核。")
    db.close()


if __name__ == "__main__":
    main()
