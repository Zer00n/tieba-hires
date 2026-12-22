# -*- coding: utf-8 -*-
"""
hires 吧帖子采集脚本（按发布时间/最新排序，抓取最近 N 个月）

用法:
  python crawler.py                        # 抓取最近 6 个月
  python crawler.py --months 3             # 抓取最近 3 个月
  python crawler.py --kw hires --months 6  # 指定吧名与时间范围
  python crawler.py --reclassify           # 扩充 singers.json 后，对已入库标题重新分类
  python crawler.py --fast                 # 只抓列表（约 1 分钟），正文用列表自带的内容
  python crawler.py --refresh 7            # 重抓最近 7 天帖子的正文和楼主回复
  python crawler.py --check                # 不写库，只核对本地与贴吧的帖子和顺序是否一致
  python crawler.py --retry-failed         # 重抓正文为空、或因多次报错被跳过的帖子

数据存入同目录下的 hires.db (SQLite)。
依赖: pip install -r requirements.txt
"""
import argparse
import asyncio
import contextlib
import json
import os
import random
import sqlite3
import sys
import time
from datetime import datetime, timedelta

import aiohttp
import aiotieba
from aiotieba.exception import HTTPStatusError

from classifier import classify, reload_dict
from db import DB_PATH, get_db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

MAX_DETAIL_FAILS = 3        # 同一帖子非网络原因失败几次后不再重试（多半已被删除）
MAX_CONSECUTIVE_FAILS = 10  # 连续失败几次就停止本次抓取（多半是断网或触发风控）

LOCK_PATH = os.path.join(BASE_DIR, "crawl-lock.db")


class CrawlBusy(RuntimeError):
    """已有另一个抓取在运行（网页或命令行窗口）。"""


@contextlib.contextmanager
def crawl_lock():
    """保证同一时间只有一个抓取，避免请求频率翻倍触发风控。

    借用 SQLite 的独占事务做跨进程锁：进程无论怎样退出，系统都会自动释放。
    """
    lock = sqlite3.connect(LOCK_PATH, timeout=0, isolation_level=None)
    try:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            raise CrawlBusy("另一个抓取正在运行，请等它结束后再试") from None
        yield
    finally:
        lock.close()


def reclassify():
    """扩充 singers.json 后，对全部已入库标题重新跑分类器。

    词典和正则优先；它们判断不了的，沿用大模型给出过的结果，不会退回"未知"。
    """
    reload_dict()
    db = get_db()
    rows = db.execute(
        "SELECT tid, title, llm_singer_type, llm_region FROM posts"
    ).fetchall()
    for row in rows:
        info = classify(row["title"] or "")
        singer_type, region = info["singer_type"], info["region"]
        if singer_type == "未知":
            singer_type = row["llm_singer_type"] or "未知"
        if region == "未知":
            region = row["llm_region"] or "未知"
        db.execute(
            "UPDATE posts SET singer_type=?, region=?, matched_name=? WHERE tid=?",
            (singer_type, region, info["matched"], row["tid"]),
        )
    db.commit()
    print(f"已重新分类 {len(rows)} 条标题（词典: singers.json，大模型结果已保留）")
    db.close()


def reset_failed(db) -> int:
    """把正文和图片都为空、或因多次报错被跳过的帖子重新放回待抓取队列。"""
    cur = db.execute(
        "UPDATE posts SET has_detail = 0, detail_fails = 0"
        " WHERE (has_detail = 0 AND detail_fails > 0) OR (has_detail = 1 AND COALESCE(content, '') = ''"
        " AND COALESCE(images, '[]') = '[]')"
    )
    db.commit()
    return cur.rowcount


def read_contents(contents):
    """从 aiotieba 的内容对象取出 (正文, 原图链接列表, 首图的小图链接)。"""
    text = (getattr(contents, "text", "") or "").strip()
    images, thumb = [], None
    for im in getattr(contents, "imgs", None) or []:
        small, big = getattr(im, "src", ""), getattr(im, "big_src", "")
        full = getattr(im, "origin_src", "") or big or small
        if full:
            if not images:
                thumb = small or big or None
            images.append(full)
    return text, images, thumb


def read_lz_replies(posts_list) -> str:
    """拼接楼主在后续楼层的回复。补充说明、更新、答疑常在这里，而请求本来就已取回前 30 楼。"""
    parts = []
    for p in posts_list:
        if getattr(p, "is_thread_author", False) and getattr(p, "floor", 1) != 1:
            text = read_contents(getattr(p, "contents", None))[0]
            if text:
                parts.append(f"【{p.floor} 楼】{text}")
    return "\n\n".join(parts)


def is_network_error(e) -> bool:
    """断网、超时、HTTP 状态异常属于临时问题，不能算到帖子头上。"""
    if hasattr(e, "exceptions"):  # aiotieba 有时返回 ExceptionGroup
        return any(is_network_error(x) for x in e.exceptions)
    return isinstance(e, (OSError, asyncio.TimeoutError, aiohttp.ClientError, HTTPStatusError))


def raise_on_error(result):
    """aiotieba 出错时不抛异常，而是返回空对象并把错误放在 .err 里，这里统一抛出。"""
    err = getattr(result, "err", None)
    if err is not None:
        raise err
    return result


def fmt_time(ts) -> str:
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return "未知时间"


def compare_with_site(db, site, pinned):
    """把贴吧返回的列表与本地"最新发帖"排序逐条对比。

    site: 按贴吧返回顺序排列的 [(tid, 发布时间)]，不含置顶帖；只比较它覆盖到的时间段。
    """
    since = min(created for _, created in site)
    local = [r[0] for r in db.execute(
        "SELECT tid FROM posts WHERE post_time >= ? ORDER BY post_time DESC, tid DESC", (since,)
    ) if r[0] not in pinned]
    site_tids = [tid for tid, _ in site]
    in_site, in_local = set(site_tids), set(local)
    common_site = [t for t in site_tids if t in in_local]
    common_local = [t for t in local if t in in_site]
    return {
        "site": len(site_tids),
        "local": len(local),
        "missing": [t for t in site_tids if t not in in_local],
        "extra": [t for t in local if t not in in_site],
        "moved": sum(a != b for a, b in zip(common_site, common_local)),
        "unsorted": sum(a[1] < b[1] for a, b in zip(site, site[1:])),
    }


def print_comparison(db, site, pinned):
    if not site:
        print("\n没有取到贴吧列表，无法核对顺序")
        return
    r = compare_with_site(db, site, pinned)

    def sample(tids):
        return "，例如 " + "、".join(f"tieba.baidu.com/p/{t}" for t in tids[:3]) if tids else ""

    print(f"\n与贴吧「按发布时间」列表核对（{fmt_time(min(c for _, c in site))} 至今，不含置顶）：")
    print(f"  贴吧 {r['site']} 条，本地 {r['local']} 条")
    print(f"  本地缺少 {len(r['missing'])} 条{sample(r['missing'])}")
    print(f"  本地多出 {len(r['extra'])} 条{sample(r['extra'])}"
          + ("（多为贴吧上已删除的帖子，本地会保留）" if r["extra"] else ""))
    print("  两边都有的帖子，先后顺序" + (
        "完全一致" if not r["moved"] else f"有 {r['moved']} 个位置不同"))
    if r["unsorted"]:
        print(f"  注意：贴吧返回的列表本身有 {r['unsorted']} 处不是按发布时间排列的")


async def crawl(args, report=None):
    """执行一次抓取，返回结果摘要。report(**进度) 会在每一步被调用，供网页显示。"""
    with crawl_lock():
        db = get_db()
        try:
            return await _crawl(args, db, report or (lambda **progress: None))
        finally:
            db.close()


async def _crawl(args, db, report):
    cutoff = int((datetime.now() - timedelta(days=30 * args.months)).timestamp())
    result = {"new": 0, "ok": 0, "fail": 0, "error": "", "limited": False}
    known = {r[0] for r in db.execute("SELECT tid FROM posts")}
    print(f"目标: {args.kw} 吧 | 范围: 最近 {args.months} 个月"
          f"（{fmt_time(cutoff)} 之后发布）| 数据库: {DB_PATH}")

    try:
        sort = aiotieba.ThreadSortType.CREATE  # 按发布时间排序（即"最新"）
    except AttributeError:
        sort = 1

    if args.retry_failed and not args.check:
        print(f"已将 {reset_failed(db)} 条空正文或多次失败的帖子放回待抓取队列")

    if args.refresh and not args.check:
        cur = db.execute("UPDATE posts SET has_detail = 0 WHERE has_detail = 1 AND post_time >= ?",
                         (int(time.time()) - args.refresh * 86400,))
        db.commit()
        print(f"已将最近 {args.refresh} 天的 {cur.rowcount} 条帖子放回待抓取队列")

    new_tids = []
    from_list = {}  # tid -> 列表自带的 (正文, 图片数)，用于和详情对比是否完整
    site, seen, pinned = [], set(), set()  # 贴吧列表的原始顺序，用于最后核对
    list_failed = False
    async with aiotieba.Client() as client:
        # ---------- 第一步：抓取帖子列表 ----------
        pn, stop = 1, False
        while not stop and pn <= args.max_pages:
            try:
                threads = raise_on_error(
                    await client.get_threads(args.kw, pn, rn=args.rn, sort=sort))
            except Exception as e:  # noqa: BLE001
                print(f"第 {pn} 页获取失败: {e}")
                list_failed = True
                result["error"] = f"贴吧列表第 {pn} 页获取失败：{e}"
                break
            objs = list(threads)
            if not objs:
                print("没有更多帖子了")
                break

            page_new = 0
            last_created = None
            for t in objs:
                if getattr(t, "is_livepost", False):
                    continue
                created = getattr(t, "create_time", 0) or 0
                is_top = getattr(t, "is_top", False)
                if is_top:
                    pinned.add(t.tid)  # 置顶帖不按时间排，不参与停止判断和顺序核对
                else:
                    last_created = created
                if created < cutoff or t.tid in seen:
                    continue
                seen.add(t.tid)
                if not is_top:
                    site.append((t.tid, created))
                if args.check:
                    continue
                # 列表自带首楼内容，先入库，抓完列表就能搜正文、看封面，不必等逐帖抓取
                text, imgs, thumb = read_contents(getattr(t, "contents", None))
                from_list[t.tid] = (text, len(imgs))
                images = json.dumps(imgs, ensure_ascii=False)
                if t.tid in known:  # 已有的帖子：更新回复数据，补上缺少的内容，不覆盖已抓到的正文
                    db.execute(
                        "UPDATE posts SET reply_num=?, last_time=?, thumb=COALESCE(thumb, ?),"
                        " content=COALESCE(NULLIF(content, ''), ?),"
                        " images=COALESCE(NULLIF(images, '[]'), ?) WHERE tid=?",
                        (t.reply_num, t.last_time or None, thumb, text, images, t.tid))
                    continue
                info = classify(t.title or "")
                db.execute(
                    "INSERT OR IGNORE INTO posts"
                    " (tid, title, url, author, post_time, singer_type, region,"
                    "  matched_name, crawled_at, reply_num, last_time, content, images, thumb)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                        t.reply_num,
                        t.last_time or None,
                        text,
                        images,
                        thumb,
                    ),
                )
                new_tids.append(t.tid)
                page_new += 1
                if len(new_tids) >= args.limit:
                    stop = result["limited"] = True
                    break

            db.commit()
            result["new"] = len(new_tids)
            report(phase="list", page=pn, new=len(new_tids))
            oldest = min(((getattr(t, "create_time", 0) or 0) for t in objs
                          if not getattr(t, "is_top", False)), default=None)
            print(f"列表第 {pn} 页: 本页新增 {page_new} 条"
                  f"（累计新增 {len(new_tids)}，本页最早发帖 {fmt_time(oldest)}）")
            # 看本页最后一条而不是遇到旧帖就停：列表里偶尔插进一条旧帖时不会漏掉后面的新帖
            if last_created is not None and last_created < cutoff:
                stop = True
            if stop:
                break
            page = getattr(threads, "page", None)
            has_more = getattr(page, "has_more", None)
            if has_more is False or (has_more is None and len(objs) < args.rn):
                break
            pn += 1
            await asyncio.sleep(random.uniform(args.sleep_min, args.sleep_max))

        print_comparison(db, site, pinned)
        if args.check:
            if list_failed:
                print("注意：帖子列表没有取完，以上只核对了已取到的部分。")
            return result
        if not list_failed:
            db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('last_update', ?)",
                       (str(int(time.time())),))
            db.commit()
        elif pn == 1:
            print("\n第一页就没有取到，本次不再逐帖抓取，请稍后重试。")
            return result

        # ---------- 第二步：抓取正文与图片 ----------
        todo = db.execute(
            "SELECT tid FROM posts WHERE has_detail = 0 AND post_time >= ?"
            " AND COALESCE(detail_fails, 0) < ? ORDER BY post_time DESC",
            (cutoff, MAX_DETAIL_FAILS),
        ).fetchall()
        if args.fast:
            print(f"\n已跳过逐帖抓取（--fast），{len(todo)} 条留待下次完整抓取")
            todo = []
        elif todo:
            minutes = len(todo) * (args.sleep_min + args.sleep_max) / 2 / 60
            print(f"\n列表内容已可在网页中搜索。开始逐帖抓取完整正文与楼主回复，"
                  f"共 {len(todo)} 条，预计约 {max(1, round(minutes))} 分钟，可随时中断")
        ok = fail = streak = 0
        compared = same_text = same_images = 0
        report(phase="detail", done=0, total=len(todo), new=len(new_tids))
        for i, row in enumerate(todo, 1):
            tid = row["tid"]
            try:
                posts = raise_on_error(await client.get_posts(tid, rn=30))
                posts_list = list(posts)
                if not posts_list:
                    raise RuntimeError("返回内容为空")
                first = None
                for p in posts_list:
                    if getattr(p, "floor", None) == 1:
                        first = p
                        break
                if first is None:
                    first = posts_list[0]
                text, imgs, thumb = read_contents(getattr(first, "contents", None))
                db.execute(
                    "UPDATE posts SET content=?, images=?, thumb=COALESCE(?, thumb),"
                    " lz_replies=?, has_detail=1 WHERE tid=?",
                    (text, json.dumps(imgs, ensure_ascii=False), thumb,
                     read_lz_replies(posts_list), tid),
                )
                if tid in from_list:
                    compared += 1
                    same_text += "".join(text.split()) == "".join(from_list[tid][0].split())
                    same_images += len(imgs) == from_list[tid][1]
                ok += 1
                streak = 0
            except Exception as e:  # noqa: BLE001
                fail += 1
                streak += 1
                print(f"  帖子 {tid} 抓取失败: {e}")
                if not is_network_error(e):  # 网络问题不计入，下次照常重试
                    db.execute("UPDATE posts SET detail_fails = COALESCE(detail_fails, 0) + 1"
                               " WHERE tid=?", (tid,))
            db.commit()  # 每条提交：不长时间占写锁，中断也不丢数据
            result.update(ok=ok, fail=fail)
            report(phase="detail", done=i, total=len(todo), new=len(new_tids), fail=fail)
            if i % 20 == 0 or i == len(todo):
                print(f"  进度 {i}/{len(todo)}（成功 {ok}，失败 {fail}）")
            if streak >= MAX_CONSECUTIVE_FAILS:
                print(f"  连续失败 {streak} 次，可能断网或触发风控，停止本次抓取，稍后重跑即可续抓")
                result["error"] = f"连续失败 {streak} 次，可能断网或触发风控，已停止。稍后再更新会接着抓"
                break
            await asyncio.sleep(random.uniform(args.sleep_min, args.sleep_max))

    # ---------- 汇总 ----------
    stats = db.execute(
        "SELECT singer_type, region, COUNT(*) n FROM posts GROUP BY singer_type, region"
        " ORDER BY n DESC"
    ).fetchall()
    total = db.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    if list_failed:
        print("\n注意：帖子列表没有抓完，请稍后重新运行补齐。")
    if compared:
        print(f"\n列表自带内容与完整抓取对比：正文一致 {same_text}/{compared}，"
              f"图片数一致 {same_images}/{compared}")
        print("  如果两项都接近全部一致，日常更新可以只用 python crawler.py --fast，"
              "代价是没有楼主回复")
    print(f"\n完成！库内共 {total} 条帖子。分类分布：")
    for s in stats:
        print(f"  {s['singer_type']} / {s['region']}: {s['n']} 条")
    print("下一步: python app.py  然后浏览器打开 http://127.0.0.1:5000")
    return result


def build_parser():
    parser = argparse.ArgumentParser(description="百度贴吧 hires 吧采集工具")
    parser.add_argument("--kw", default="hires", help="吧名（默认 hires）")
    parser.add_argument("--months", type=int, default=6, help="抓取最近 N 个月（默认 6）")
    parser.add_argument("--rn", type=int, default=100, help="每页帖子数（默认 100）")
    parser.add_argument("--max-pages", type=int, default=200, help="最多翻多少页列表（安全上限）")
    parser.add_argument("--limit", type=int, default=2000, help="单次运行最多新增帖子数")
    parser.add_argument("--sleep-min", type=float, default=2.0, help="请求最小间隔秒数")
    parser.add_argument("--sleep-max", type=float, default=4.0, help="请求最大间隔秒数")
    parser.add_argument("--fast", action="store_true",
                        help="只抓列表，正文用列表自带的内容，不逐帖抓取")
    parser.add_argument("--refresh", type=int, default=0, metavar="天数",
                        help="重抓最近 N 天帖子的正文和楼主回复")
    parser.add_argument("--check", action="store_true",
                        help="不写库，只核对本地与贴吧的帖子和顺序是否一致")
    parser.add_argument("--retry-failed", action="store_true",
                        help="重抓正文为空、或因多次报错被跳过的帖子")
    parser.add_argument("--reclassify", action="store_true",
                        help="不抓取，只对已入库标题重新分类")
    return parser


def main():
    args = build_parser().parse_args()
    if args.reclassify:
        reclassify()
        return
    try:
        asyncio.run(crawl(args))
    except CrawlBusy as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        print("\n已手动中断，已抓取的数据已保存，下次运行会增量续抓")
        sys.exit(0)


if __name__ == "__main__":
    main()
