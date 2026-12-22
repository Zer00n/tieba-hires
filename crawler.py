# -*- coding: utf-8 -*-
"""
hires 吧帖子采集脚本（按发布时间/最新排序，抓取最近 N 个月）

用法:
  python crawler.py                        # 抓取最近 6 个月
  python crawler.py --months 3             # 抓取最近 3 个月
  python crawler.py --kw hires --months 6  # 指定吧名与时间范围
  python crawler.py --reclassify           # 扩充 singers.json 后，对已入库标题重新分类
  python crawler.py --bduss <你的BDUSS>    # 可选：登录后抓取（公开吧一般无需登录）

数据存入同目录下的 hires.db (SQLite，含 FTS5 全文索引)。
依赖: pip install -r requirements.txt
"""
import argparse
import asyncio
import json
import os
import random
import sys
from datetime import datetime, timedelta

import aiotieba

from classifier import classify, reload_dict
from db import DB_PATH, get_db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def reclassify():
    """扩充 singers.json 后，对全部已入库标题重新跑分类器。"""
    reload_dict()
    db = get_db()
    rows = db.execute("SELECT tid, title FROM posts").fetchall()
    for row in rows:
        info = classify(row["title"] or "")
        db.execute(
            "UPDATE posts SET singer_type=?, region=?, matched_name=? WHERE tid=?",
            (info["singer_type"], info["region"], info["matched"], row["tid"]),
        )
    db.commit()
    print(f"已重新分类 {len(rows)} 条标题（词典: singers.json）")
    db.close()


def fmt_time(ts) -> str:
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return "未知时间"


async def crawl(args):
    cutoff = int((datetime.now() - timedelta(days=30 * args.months)).timestamp())
    db = get_db()
    known = {r[0] for r in db.execute("SELECT tid FROM posts")}
    print(f"目标: {args.kw} 吧 | 范围: 最近 {args.months} 个月"
          f"（{fmt_time(cutoff)} 之后发布）| 数据库: {DB_PATH}")

    try:
        sort = aiotieba.ThreadSortType.CREATE  # 按发布时间排序（即"最新"）
    except AttributeError:
        sort = 1

    new_tids = []
    async with aiotieba.Client() as client:
        if args.bduss:
            try:
                await client.login(args.bduss)
                print("已登录（BDUSS）")
            except Exception as e:  # noqa: BLE001
                print(f"登录失败（公开吧可忽略）: {e}")

        # ---------- 第一步：抓取帖子列表 ----------
        pn, stop = 1, False
        while not stop and pn <= args.max_pages:
            try:
                threads = await client.get_threads(args.kw, pn, rn=args.rn, sort=sort)
            except Exception as e:  # noqa: BLE001
                print(f"第 {pn} 页获取失败: {e}")
                break
            objs = list(threads)
            if not objs:
                print("没有更多帖子了")
                break

            page_new = 0
            for t in objs:
                if getattr(t, "is_livepost", False):
                    continue
                if (getattr(t, "create_time", 0) or 0) < cutoff:
                    stop = True  # 已按发布时间排序，遇到更早的即可停止
                    break
                if t.tid in known or t.tid in new_tids:
                    continue
                info = classify(t.title or "")
                db.execute(
                    "INSERT OR IGNORE INTO posts"
                    " (tid, title, url, author, post_time, singer_type, region,"
                    "  matched_name, crawled_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        t.tid,
                        (t.title or "").strip(),
                        f"https://tieba.baidu.com/p/{t.tid}",
                        getattr(getattr(t, "user", None), "show_name", "")
                        or getattr(getattr(t, "user", None), "nick_name", ""),
                        t.create_time,
                        info["singer_type"],
                        info["region"],
                        info["matched"],
                        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    ),
                )
                new_tids.append(t.tid)
                page_new += 1
                if len(new_tids) >= args.limit:
                    stop = True
                    break

            db.commit()
            oldest = min((getattr(t, "create_time", 0) or 0) for t in objs)
            print(f"列表第 {pn} 页: 本页新增 {page_new} 条"
                  f"（累计新增 {len(new_tids)}，本页最早发帖 {fmt_time(oldest)}）")
            if stop:
                break
            page = getattr(threads, "page", None)
            has_more = getattr(page, "has_more", None)
            if has_more is False or (has_more is None and len(objs) < args.rn):
                break
            pn += 1
            await asyncio.sleep(random.uniform(args.sleep_min, args.sleep_max))

        # ---------- 第二步：抓取正文与图片 ----------
        todo = db.execute(
            "SELECT tid FROM posts WHERE has_detail = 0 AND post_time >= ?"
            " ORDER BY post_time DESC",
            (cutoff,),
        ).fetchall()
        print(f"\n开始抓取正文与图片，共 {len(todo)} 条待处理")
        ok = fail = 0
        for i, row in enumerate(todo, 1):
            tid = row["tid"]
            try:
                posts = await client.get_posts(tid, rn=30)
                posts_list = list(posts)
                first = None
                for p in posts_list:
                    if getattr(p, "floor", None) == 1:
                        first = p
                        break
                if first is None and posts_list:
                    first = posts_list[0]
                text, imgs = "", []
                contents = getattr(first, "contents", None) if first else None
                if contents is not None:
                    text = (getattr(contents, "text", "") or "").strip()
                    for im in getattr(contents, "imgs", []) or []:
                        src = getattr(im, "origin_src", "") or getattr(im, "big_src", "") \
                            or getattr(im, "src", "")
                        if src:
                            imgs.append(src)
                db.execute(
                    "UPDATE posts SET content=?, images=?, has_detail=1 WHERE tid=?",
                    (text, json.dumps(imgs, ensure_ascii=False), tid),
                )
                ok += 1
            except Exception as e:  # noqa: BLE001
                fail += 1
                print(f"  帖子 {tid} 抓取失败: {e}")
            if i % 20 == 0 or i == len(todo):
                db.commit()
                print(f"  进度 {i}/{len(todo)}（成功 {ok}，失败 {fail}）")
            await asyncio.sleep(random.uniform(args.sleep_min, args.sleep_max))

    # ---------- 汇总 ----------
    stats = db.execute(
        "SELECT singer_type, region, COUNT(*) n FROM posts GROUP BY singer_type, region"
        " ORDER BY n DESC"
    ).fetchall()
    total = db.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    print(f"\n完成！库内共 {total} 条帖子。分类分布：")
    for s in stats:
        print(f"  {s['singer_type']} / {s['region']}: {s['n']} 条")
    print("下一步: python app.py  然后浏览器打开 http://127.0.0.1:5000")
    db.close()


def main():
    parser = argparse.ArgumentParser(description="百度贴吧 hires 吧采集工具")
    parser.add_argument("--kw", default="hires", help="吧名（默认 hires）")
    parser.add_argument("--months", type=int, default=6, help="抓取最近 N 个月（默认 6）")
    parser.add_argument("--rn", type=int, default=100, help="每页帖子数（默认 100）")
    parser.add_argument("--max-pages", type=int, default=200, help="最多翻多少页列表（安全上限）")
    parser.add_argument("--limit", type=int, default=2000, help="单次运行最多新增帖子数")
    parser.add_argument("--sleep-min", type=float, default=2.0, help="请求最小间隔秒数")
    parser.add_argument("--sleep-max", type=float, default=4.0, help="请求最大间隔秒数")
    parser.add_argument("--bduss", default="", help="可选：百度 BDUSS Cookie，公开吧无需")
    parser.add_argument("--reclassify", action="store_true",
                        help="不抓取，只对已入库标题重新分类")
    args = parser.parse_args()

    if args.reclassify:
        reclassify()
        return
    try:
        asyncio.run(crawl(args))
    except KeyboardInterrupt:
        print("\n已手动中断，已抓取的数据已保存，下次运行会增量续抓")
        sys.exit(0)


if __name__ == "__main__":
    main()
