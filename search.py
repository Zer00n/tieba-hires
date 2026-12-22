# -*- coding: utf-8 -*-
"""查询层：搜索、筛选、分页与统计。只依赖标准库 + db.py，可独立测试。"""
import json
import time
from datetime import datetime

from db import get_db

PER_PAGE = 24


def parse_images(raw):
    try:
        data = json.loads(raw or "[]")
        return data if isinstance(data, list) else []
    except (ValueError, TypeError):
        return []


def build_filters(args):
    """根据参数构造 SQL 过滤条件（不含全文搜索）。args 为 dict-like。"""
    where, params = [], []
    singer_type = (args.get("singer_type") or "").strip()
    region = (args.get("region") or "").strip()
    period = (args.get("period") or "").strip()
    fav = (args.get("fav") or "").strip()
    read = (args.get("read") or "").strip()

    if singer_type:
        where.append("p.singer_type = ?")
        params.append(singer_type)
    if region:
        where.append("p.region = ?")
        params.append(region)
    if period.isdigit():
        cutoff = int(time.time()) - int(period) * 86400
        where.append("p.post_time >= ?")
        params.append(cutoff)
    if fav == "1":
        where.append("p.fav = 1")
    if read in ("0", "1"):          # 0=只看未读，1=只看已读
        where.append("p.is_read = ?")
        params.append(int(read))
    return where, params


def add_keywords(q: str, where: list, params: list) -> None:
    """按空格拆词，每个词都要出现在标题或正文里（AND）。

    用 LIKE 而不是 FTS5：FTS5 默认分词器把连写的中文当成一个词，搜不到其中的歌手名；
    trigram 分词器又查不了两个字的词（王菲、张杰）。这个数据量下全表扫描只要几毫秒。
    """
    for word in q.split():
        for ch in "\\%_":  # 转义 LIKE 通配符，反斜杠必须最先处理
            word = word.replace(ch, "\\" + ch)
        where.append("(p.title LIKE ? ESCAPE '\\' OR p.content LIKE ? ESCAPE '\\')")
        params += [f"%{word}%"] * 2


def run_search(args, limit=None, offset=0):
    """返回 (rows, total)。"""
    where, params = build_filters(args)
    add_keywords(args.get("q") or "", where, params)
    base = "FROM posts p" + (" WHERE " + " AND ".join(where) if where else "")
    db = get_db()
    total = db.execute(f"SELECT COUNT(*) {base}", params).fetchone()[0]
    rows = db.execute(
        f"SELECT p.* {base} ORDER BY p.post_time DESC LIMIT ? OFFSET ?",
        params + [limit or PER_PAGE, offset],
    ).fetchall()
    db.close()
    return rows, total


def fmt_time(ts) -> str:
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return "-"


def enrich(rows, snippet_len=150, with_content=False):
    """把 sqlite Row 列表转成前端友好的 dict 列表。"""
    out = []
    for r in rows:
        d = dict(r)
        imgs = parse_images(d.get("images"))
        d["snippet"] = (d.get("content") or "").strip()[:snippet_len]
        d["img_count"] = len(imgs)
        d["first_img"] = imgs[0] if imgs else ""
        d["time_str"] = fmt_time(d.get("post_time"))
        if not with_content:
            d.pop("content", None)
        d.pop("images", None)
        out.append(d)
    return out


def get_stats():
    """仪表盘统计数据。"""
    db = get_db()
    one = lambda sql, p=(): db.execute(sql, p).fetchone()[0]  # noqa: E731
    stats = {
        "total": one("SELECT COUNT(*) FROM posts"),
        "fav": one("SELECT COUNT(*) FROM posts WHERE fav=1"),
        "read": one("SELECT COUNT(*) FROM posts WHERE is_read=1"),
        "unread": one("SELECT COUNT(*) FROM posts WHERE is_read=0 OR is_read IS NULL"),
        "unknown": one("SELECT COUNT(*) FROM posts WHERE singer_type='未知'"
                       " OR region='未知'"),
        "with_images": one("SELECT COUNT(*) FROM posts WHERE images IS NOT NULL"
                           " AND images != '[]'"),
        "latest": one("SELECT MAX(post_time) FROM posts") or 0,
        "by_type": {},
        "by_region": {},
    }
    for row in db.execute("SELECT singer_type t, COUNT(*) n FROM posts"
                          " GROUP BY t ORDER BY n DESC"):
        stats["by_type"][row["t"]] = row["n"]
    for row in db.execute("SELECT region r, COUNT(*) n FROM posts"
                          " GROUP BY r ORDER BY n DESC"):
        stats["by_region"][row["r"]] = row["n"]
    db.close()
    return stats
