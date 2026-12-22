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

处理过的标题会记下时间，下次不再重复发送。换了模型想重跑：
  python mistral_classify.py --retry
让大模型补认所有还没有艺人名的标题（条数较多，会增加用量）：
  python mistral_classify.py --artists
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

import requests

from classifier import canonical_name, load_dict
from db import get_db

API_URL = os.environ.get(
    "LLM_API_BASE", "https://api.mistral.ai/v1/chat/completions"
).rstrip("/")
if not API_URL.endswith("/chat/completions"):
    API_URL += "/chat/completions"

API_KEY = os.environ.get("LLM_API_KEY") or os.environ.get("MISTRAL_API_KEY")
MODEL = os.environ.get("LLM_MODEL", "mistral-small-latest")
BATCH = 25
MAX_RETRIES = 3  # 限流、超时、服务端错误的重试次数

SINGER_TYPES = ("男歌手", "女歌手", "组合")
REGIONS = ("内地", "港澳台", "日韩", "欧美", "其他")
NOT_ARTIST = {"未知", "无", "群星", "合辑", "various artists", "unknown", "none", "null"}

PROMPT = """你是音乐数据标注员。下面是百度贴吧 hires 吧（分享 Hi-Res 无损音乐为主）的帖子标题列表。
请判断每个标题主要讨论的歌手/音乐人，返回分类结果。

singer_type 取值: "男歌手" / "女歌手" / "组合" / "未知"
region 取值: "内地" / "港澳台" / "日韩" / "欧美" / "其他" / "未知"
artist: 主要歌手/组合的名字。华人用简体中文名，其他用最通行的名字；有多位时只写第一位

规则:
- 组合、乐队、男团、女团一律归 "组合"
- 判断依据是标题中提到的歌手名或明显线索；完全无法判断才用 "未知"
- 标题没有提到具体歌手、只提到器材或求助、或你不确定时，artist 写 ""，不要猜

只输出 JSON，格式:
{"results": [{"tid": 帖子ID, "singer_type": "...", "region": "...", "artist": "..."}]}

标题列表:
{titles}
"""


def chunks(lst, n):
    for i in range(0, len(lst), n):
        yield lst[i:i + n]


class ConfigError(RuntimeError):
    """地址、密钥、模型名或余额有问题，换一批标题重试也没用，应立即停止。"""


def call_api(api_key, payload):
    """调用一次接口。限流、超时、5xx 会等待后重试，其余错误带着服务端原文抛出。"""
    for attempt in range(MAX_RETRIES + 1):
        wait = 2 ** (attempt + 1)
        try:
            resp = requests.post(
                API_URL, headers={"Authorization": f"Bearer {api_key}"},
                json=payload, timeout=120,
            )
        except (requests.ConnectionError, requests.Timeout) as e:
            error = f"网络错误: {e}"
        else:
            if resp.ok:
                return resp.json()["choices"][0]["message"]["content"] or ""
            error = f"HTTP {resp.status_code}: {resp.text[:300]}"
            if resp.status_code in (401, 402, 403, 404):
                raise ConfigError(error)
            if resp.status_code != 429 and resp.status_code < 500:
                raise ValueError(error)
            retry_after = resp.headers.get("Retry-After", "")
            if retry_after.isdigit():
                wait = min(int(retry_after), 60)
        if attempt < MAX_RETRIES:
            print(f"  {error}，{wait} 秒后重试")
            time.sleep(wait)
    raise RuntimeError(error)


def clean_artist(name) -> str:
    """整理模型给出的艺人名，统一成词典写法；无效时返回空串。"""
    name = name.strip() if isinstance(name, str) else ""
    if not name or len(name) > 40 or name.lower() in NOT_ARTIST:
        return ""
    return canonical_name(name)


def parse_results(content, tids):
    """从模型回复里取出分类结果，丢弃格式不对或不属于本批的条目。"""
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("返回内容里没有 JSON")
    results = json.loads(content[start:end + 1]).get("results")
    if not isinstance(results, list):
        raise ValueError("返回的 JSON 里没有 results 列表")
    out = {}
    for item in results:
        if not isinstance(item, dict):
            continue
        try:
            tid = int(item.get("tid"))
        except (TypeError, ValueError):
            continue
        if tid in tids:
            st, rg = item.get("singer_type"), item.get("region")
            artist = clean_artist(item.get("artist"))
            known = load_dict().get(artist)
            if known:  # 词典里有的艺人，类型和地区以词典为准
                st, rg = known.get("gender"), known.get("region")
            out[tid] = (st if st in SINGER_TYPES else None, rg if rg in REGIONS else None, artist)
    return out


def classify_batch(api_key, batch):
    """返回 {tid: (singer_type 或 None, region 或 None, 艺人名或空串)}。"""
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
    tids = {t for t, _ in batch}
    try:
        return parse_results(
            call_api(api_key, {**payload, "response_format": {"type": "json_object"}}), tids)
    except (ValueError, KeyError, IndexError, TypeError) as e:
        # 部分兼容服务不支持 response_format，去掉后再试一次
        print(f"  JSON 模式未成功（{e}），改用普通模式重试")
        return parse_results(call_api(api_key, payload), tids)


def main():
    parser = argparse.ArgumentParser(description="用大模型补全未知分类")
    parser.add_argument("--retry", action="store_true",
                        help="连同以前发送过、仍为未知的标题一起重新发送")
    parser.add_argument("--artists", action="store_true",
                        help="同时发送所有还没有艺人名的标题，用于补全艺人")
    args = parser.parse_args()
    if not API_KEY:
        sys.exit("请先设置环境变量 LLM_API_KEY（或 MISTRAL_API_KEY）")

    db = get_db()
    unknown = "(singer_type='未知' OR region='未知')"
    where = unknown if args.retry else f"({unknown} AND llm_tried_at IS NULL)"
    if args.artists:
        where += " OR (matched_name IS NULL AND llm_artist IS NULL)"
    rows = db.execute(f"SELECT tid, title FROM posts WHERE {where}").fetchall()
    if not rows:
        print("没有待智能分类的标题。以前发送过仍为未知的，可加 --retry 重新发送。")
        db.close()
        return
    print(f"接口: {API_URL}")
    print(f"模型: {MODEL}")
    print(f"共 {len(rows)} 条标题待智能分类，每批 {BATCH} 条")

    done = 0
    for batch in chunks(rows, BATCH):
        try:
            results = classify_batch(API_KEY, batch)
        except ConfigError as e:
            db.close()
            sys.exit(f"接口拒绝请求，请检查地址、密钥、模型名和余额。\n{e}")
        except Exception as e:  # noqa: BLE001
            print(f"本批调用失败，跳过: {e}")
            continue
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for tid, (st, rg, artist) in results.items():
            # 只填补仍为"未知"的字段，不覆盖已有分类；原始结果另存，供重新分类时兜底
            db.execute(
                "UPDATE posts SET"
                " singer_type = CASE WHEN singer_type='未知' THEN COALESCE(?, '未知')"
                "   ELSE singer_type END,"
                " region = CASE WHEN region='未知' THEN COALESCE(?, '未知') ELSE region END,"
                " llm_singer_type = COALESCE(?, llm_singer_type),"
                " llm_region = COALESCE(?, llm_region),"
                " llm_artist = ?,"
                " llm_tried_at = ?"
                " WHERE tid=?",
                (st, rg, st, rg, artist, now, tid),
            )
        db.commit()
        done += len(results)
        print(f"  进度 {done}/{len(rows)}")
        time.sleep(1)

    left = db.execute(f"SELECT COUNT(*) FROM posts WHERE {unknown}").fetchone()[0]
    print(f"完成。剩余未知分类 {left} 条。扩充 singers.json 后可运行"
          " python crawler.py --reclassify，大模型结果会保留。")
    db.close()


if __name__ == "__main__":
    main()
