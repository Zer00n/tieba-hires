# -*- coding: utf-8 -*-
"""回归测试，不访问外网。在项目根目录运行: python -m unittest discover tests"""
import argparse
import asyncio
import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import aiohttp  # noqa: E402
import aiotieba  # noqa: E402
from aiotieba.api.get_posts._classdef import Contents_p, Post, Posts  # noqa: E402
from aiotieba.api.get_threads._classdef import Contents_t, FragImage_t, Page_t, Thread, Threads  # noqa: E402,E501
from aiotieba.exception import TiebaServerError  # noqa: E402

import app  # noqa: E402
import crawler  # noqa: E402
import updater  # noqa: E402
import db  # noqa: E402
import mistral_classify as llm  # noqa: E402
from classifier import canonical_name, classify, load_dict  # noqa: E402
from search import enrich, get_stats, pinyin_key, run_search  # noqa: E402

DAY = 86400
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 64

# V1.0 的建库语句（节选），用来验证老库升级
V1_SCHEMA = """
CREATE TABLE posts (tid INTEGER PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL,
  author TEXT, post_time INTEGER, content TEXT, images TEXT, singer_type TEXT DEFAULT '未知',
  region TEXT DEFAULT '未知', matched_name TEXT, fav INTEGER DEFAULT 0,
  is_read INTEGER DEFAULT 0, has_detail INTEGER DEFAULT 0, crawled_at TEXT);
CREATE VIRTUAL TABLE posts_fts USING fts5(title, content, content='posts', content_rowid='tid');
CREATE TRIGGER posts_fts_ai AFTER INSERT ON posts BEGIN
  INSERT INTO posts_fts(rowid, title, content) VALUES (new.tid, new.title, new.content); END;
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(db, "DB_PATH", os.path.join(self.tmp.name, "t.db"))
        patcher.start()
        self.addCleanup(patcher.stop)
        lock = mock.patch.object(crawler, "LOCK_PATH", os.path.join(self.tmp.name, "lock.db"))
        lock.start()
        self.addCleanup(lock.stop)

    def add(self, tid, title, **kw):
        row = {"tid": tid, "title": title, "url": "u", "post_time": int(time.time()), **kw}
        con = db.get_db()
        con.execute(f"INSERT INTO posts({','.join(row)}) VALUES({','.join('?' * len(row))})",
                    list(row.values()))
        con.commit()
        con.close()

    def row(self, tid):
        con = db.get_db()
        try:
            return dict(con.execute("SELECT * FROM posts WHERE tid=?", (tid,)).fetchone())
        finally:
            con.close()


class FakeClient:
    """假的贴吧客户端。threads / posts 为返回值，或接收参数的函数。"""
    threads = staticmethod(lambda pn: Threads([], Page_t()))
    posts = staticmethod(lambda tid: Posts())

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def get_threads(self, kw, pn, rn, sort):
        return self.threads(pn)

    async def get_posts(self, tid, rn):
        return self.posts(tid)


def failed(cls, err):
    obj = cls()
    obj.err = err
    return obj


def fill(contents, text, *names):
    contents.__dict__["text"] = text
    contents.imgs = [FragImage_t(src=f"http://b.baidu.com/s/{n}.jpg", big_src="",
                                 origin_src=f"http://b.baidu.com/o/{n}.jpg") for n in names]
    return contents


def ok_posts(text="正文", *names, replies=()):
    posts = [Post(contents=fill(Contents_p(), text, *names), floor=1, is_thread_author=True)]
    for floor, is_lz, reply in replies:
        posts.append(Post(contents=fill(Contents_p(), reply), floor=floor, is_thread_author=is_lz))
    return Posts(posts)


class CrawlerTest(Base):
    def crawl(self, threads=None, posts=None, **kw):
        args = dict(kw="hires", months=6, rn=100, max_pages=5, limit=2000,
                    sleep_min=0, sleep_max=0, retry_failed=False, check=False, fast=False, refresh=0)
        args.update(kw)
        attrs = {}
        if threads:
            attrs["threads"] = staticmethod(threads)
        if posts:
            attrs["posts"] = staticmethod(posts)
        client = type("C", (FakeClient,), attrs)
        out = io.StringIO()
        with mock.patch.object(aiotieba, "Client", client), contextlib.redirect_stdout(out):
            asyncio.run(crawler.crawl(argparse.Namespace(**args)))
        return out.getvalue()

    def test_network_error_is_not_success(self):
        self.add(1, "a")
        err = aiohttp.ClientError("断网")
        for _ in range(4):
            out = self.crawl(posts=lambda tid: failed(Posts, err))
        self.assertIn("成功 0，失败 1", out)
        out = self.crawl(lambda pn: failed(Threads, err), lambda tid: self.fail("不应再逐帖抓取"))
        self.assertIn("第 1 页获取失败", out)
        self.assertEqual((self.row(1)["has_detail"], self.row(1)["detail_fails"]), (0, 0))
        self.crawl(posts=lambda tid: ok_posts())
        self.assertEqual((self.row(1)["has_detail"], self.row(1)["content"]), (1, "正文"))

    def test_deleted_post_skipped_after_limit(self):
        self.add(1, "a")
        calls = []

        def deleted(tid):
            calls.append(tid)
            return failed(Posts, TiebaServerError(4, "已删除"))
        for _ in range(crawler.MAX_DETAIL_FAILS + 2):
            self.crawl(posts=deleted)
        self.assertEqual(len(calls), crawler.MAX_DETAIL_FAILS)
        self.crawl(posts=lambda tid: ok_posts(), retry_failed=True)
        self.assertEqual(self.row(1)["has_detail"], 1)

    def test_stops_after_consecutive_failures(self):
        for i in range(30):
            self.add(i + 1, "a")
        calls = []

        def down(tid):
            calls.append(tid)
            return failed(Posts, aiohttp.ClientError("断网"))
        self.crawl(posts=down)
        self.assertEqual(len(calls), crawler.MAX_CONSECUTIVE_FAILS)

    def test_retry_failed_only_resets_empty(self):
        self.add(1, "空", has_detail=1, content="", images="[]")
        self.add(2, "有正文", has_detail=1, content="x", images="[]")
        self.add(3, "只有图", has_detail=1, content="", images='["u"]')
        con = db.get_db()
        self.assertEqual(crawler.reset_failed(con), 1)
        con.close()
        self.assertEqual([self.row(i)["has_detail"] for i in (1, 2, 3)], [0, 1, 1])

    def test_old_pinned_thread_does_not_stop_crawl(self):
        now = int(time.time())

        def threads(pn):
            return Threads([
                Thread(title="吧规", tid=1, pid=1, is_top=True, create_time=now - 900 * DAY),
                Thread(title="新帖", tid=2, pid=2, create_time=now - DAY),
                Thread(title="旧帖", tid=3, pid=3, create_time=now - 400 * DAY),
                Thread(title="更旧", tid=4, pid=4, create_time=now - 401 * DAY),
            ], Page_t(has_more=True))
        self.crawl(threads, lambda tid: ok_posts())
        con = db.get_db()
        self.assertEqual([r[0] for r in con.execute("SELECT tid FROM posts")], [2])
        con.close()

    def test_stray_old_thread_does_not_stop_crawl(self):
        now = int(time.time())
        pages = {1: [(1, 1), (2, 400), (3, 2)], 2: [(4, 3), (5, 300)], 3: [(6, 301)]}
        asked = []

        def threads(pn):
            asked.append(pn)
            return Threads([Thread(title="a", tid=t, pid=t, create_time=now - d * DAY)
                            for t, d in pages[pn]], Page_t(has_more=True))
        out = self.crawl(threads, lambda tid: ok_posts())
        self.assertEqual(asked, [1, 2])
        self.assertIn("贴吧 3 条，本地 3 条", out)
        self.assertIn("先后顺序完全一致", out)

    def test_known_thread_reply_data_updated(self):
        now = int(time.time())
        self.add(1, "a", post_time=now - DAY, has_detail=1, content="x", fav=1)

        def threads(pn):
            return Threads([Thread(title="a", tid=1, pid=1, create_time=now - DAY,
                                   reply_num=7, last_time=now)], Page_t(has_more=False))
        self.crawl(threads)
        row = self.row(1)
        self.assertEqual((row["reply_num"], row["last_time"], row["fav"], row["content"]),
                         (7, now, 1, "x"))

    @staticmethod
    def one_thread(text, *names):
        now = int(time.time())
        return lambda pn: Threads([Thread(
            title="周杰伦", tid=1, pid=1, create_time=now - DAY, reply_num=1, last_time=now,
            contents=fill(Contents_t(), text, *names))], Page_t(has_more=False))

    def test_list_content_searchable_before_detail(self):
        out = self.crawl(self.one_thread("列表正文", "a", "b"), fast=True)
        row = self.row(1)
        self.assertEqual((row["has_detail"], row["content"], row["thumb"]),
                         (0, "列表正文", "http://b.baidu.com/s/a.jpg"))
        self.assertEqual(run_search({"q": "列表正文"})[1], 1)
        self.assertIn("--fast", out)
        # 之后完整抓取：详情覆盖列表内容，并给出一致率
        out = self.crawl(self.one_thread("列表正文", "a", "b"),
                         lambda tid: ok_posts("列表正文 完整版", "a", "b"))
        self.assertEqual((self.row(1)["has_detail"], self.row(1)["content"]),
                         (1, "列表正文 完整版"))
        self.assertIn("正文一致 0/1，图片数一致 1/1", out)
        # 再抓一次列表，不能用列表内容覆盖完整正文
        self.crawl(self.one_thread("列表正文", "a"))
        self.assertEqual(self.row(1)["content"], "列表正文 完整版")
        self.assertIn("/o/b.jpg", self.row(1)["images"])

    def test_lz_replies_saved_and_searchable(self):
        self.crawl(self.one_thread("正文"), lambda tid: ok_posts("正文", replies=[
            (2, True, "补充曲目表"), (3, False, "路人留言"), (4, True, ""), (5, True, "已更新")]))
        self.assertEqual(self.row(1)["lz_replies"], "【2 楼】补充曲目表\n\n【5 楼】已更新")
        self.assertEqual((run_search({"q": "曲目"})[1], run_search({"q": "路人"})[1]), (1, 0))
        calls = []

        def again(tid):
            calls.append(tid)
            return ok_posts("改过的正文")
        self.crawl(posts=again)
        self.assertEqual(calls, [])
        self.crawl(posts=again, refresh=7)
        self.assertEqual((calls, self.row(1)["content"]), ([1], "改过的正文"))

    def test_check_reports_difference_without_writing(self):
        now = int(time.time())
        self.add(1, "a", post_time=now - 10)
        self.add(2, "已删除", post_time=now - 20)
        self.add(3, "b", post_time=now - 30)
        self.add(5, "c", post_time=now - 40)
        listed = [(9, 900 * DAY, True), (4, 5, False), (3, 30, False), (1, 10, False),
                  (5, 40, False)]

        def threads(pn):
            return Threads([Thread(title="t", tid=t, pid=t, is_top=top, create_time=now - ago)
                            for t, ago, top in listed], Page_t(has_more=False))

        def no_detail(tid):
            raise AssertionError("--check 不应抓正文")
        out = self.crawl(threads, no_detail, check=True)
        for text in ("贴吧 4 条，本地 4 条", "本地缺少 1 条，例如 tieba.baidu.com/p/4",
                     "本地多出 1 条，例如 tieba.baidu.com/p/2", "有 2 个位置不同",
                     "有 1 处不是按发布时间排列"):
            self.assertIn(text, out)
        con = db.get_db()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM posts").fetchone()[0], 4)
        con.close()

    def test_each_post_committed(self):
        """抓取途中网页要能写库：每条提交后不应持有写锁。"""
        for i in range(3):
            self.add(i + 1, "a", post_time=int(time.time()) - i)
        seen = []

        def posts(tid):
            other = sqlite3.connect(db.DB_PATH, timeout=0)
            other.execute("UPDATE posts SET fav = 1 WHERE tid = ?", (tid,))
            other.commit()
            seen.append(other.execute("SELECT SUM(has_detail) FROM posts").fetchone()[0])
            other.close()
            return ok_posts()
        self.crawl(posts=posts)
        self.assertEqual(seen, [0, 1, 2])

    def test_reclassify_keeps_llm_result(self):
        self.add(1, "蔡琴 渡口", singer_type="女歌手", region="港澳台",
                 llm_singer_type="女歌手", llm_region="港澳台")
        self.add(2, "Premium 合集", singer_type="女歌手", region="日韩", matched_name="IU")
        self.add(3, "周杰伦七里香")
        with contextlib.redirect_stdout(io.StringIO()):
            crawler.reclassify()
        got = [(self.row(i)["singer_type"], self.row(i)["region"]) for i in (1, 2, 3)]
        self.assertEqual(got, [("女歌手", "港澳台"), ("未知", "未知"), ("男歌手", "港澳台")])


class MigrationTest(Base):
    def test_upgrade_from_v1(self):
        con = sqlite3.connect(db.DB_PATH)
        con.executescript(V1_SCHEMA)
        con.execute("INSERT INTO posts(tid,title,url,singer_type,region,fav,is_read)"
                    " VALUES(1,'蔡琴 渡口','u','女歌手','港澳台',1,1)")
        con.execute("INSERT INTO posts(tid,title,url,singer_type,region,matched_name)"
                    " VALUES(2,'周杰伦','u','男歌手','港澳台','周杰伦')")
        con.commit()
        con.close()
        for _ in range(2):  # 重复打开不应重复升级
            db.get_db().close()
        one, two = self.row(1), self.row(2)
        self.assertEqual((one["fav"], one["is_read"], one["llm_singer_type"], one["llm_region"]),
                         (1, 1, "女歌手", "港澳台"))
        self.assertIsNone(two["llm_region"])
        con = db.get_db()
        left = con.execute("SELECT COUNT(*) FROM sqlite_master"
                           " WHERE name LIKE 'posts_fts%'").fetchone()[0]
        con.close()
        self.assertEqual(left, 0)
        self.add(3, "升级后可写入")


class SearchTest(Base):
    def test_chinese_substring_and_wildcards(self):
        self.add(1, "求王菲的寓言无损", content="链接在二楼")
        self.add(2, "周杰伦七里香FLAC 100%无损")
        for q, want in [("王菲", 1), ("七里香", 1), ("flac", 1), ("二楼", 1), ("无损", 2),
                        ("王菲 二楼", 1), ("王菲 七里香", 0), ("0%", 1), ("_", 0), ("", 2)]:
            self.assertEqual(run_search({"q": q})[1], want, q)


class SortTest(Base):
    def test_sorts(self):
        rows = [(1, "周杰伦", 5, 100), (2, None, 9, 900), (3, "Adele", None, None),
                (4, "蔡依林", 1, 500), (5, "周杰伦", 0, 50), (6, "单依纯", 5, 200)]
        for tid, name, replies, last in rows:
            self.add(tid, "t", matched_name=name, reply_num=replies, last_time=last,
                     post_time=1000 if tid in (4, 5) else 1000 + tid)
        want = {"new": [6, 3, 2, 1, 5, 4], "old": [4, 5, 1, 2, 3, 6],
                "reply": [2, 4, 6, 1, 5, 3], "hot": [2, 6, 1, 4, 5, 3],
                "artist": [3, 4, 6, 1, 5, 2]}
        want["; DROP TABLE posts"] = want[""] = want["new"]
        for sort, tids in want.items():
            self.assertEqual([r["tid"] for r in run_search({"sort": sort})[0]], tids, sort)
            paged = [run_search({"sort": sort}, limit=1, offset=i)[0][0]["tid"] for i in range(6)]
            self.assertEqual(paged, tids, sort)

    def test_pinyin_key(self):
        self.assertEqual([pinyin_key(n) for n in ("S.H.E", "(G)I-DLE", "曾轶可", "朴树", None)],
                         ["she", "gidle", "zengyike", "pushu", ""])


class ArtistTest(Base):
    def test_filter_and_ranking(self):
        self.add(1, "a", matched_name="周杰伦", llm_artist="别人", thumb="t", images='["o"]')
        self.add(2, "b", llm_artist="周杰伦")
        self.add(3, "c", llm_artist="")
        self.add(4, "d", matched_name="Adele")
        rows, total = run_search({"artist": "周杰伦", "sort": "old"})
        self.assertEqual((total, [r["artist"] for r in enrich(rows)]), (2, ["周杰伦"] * 2))
        first = enrich(rows)[0]
        self.assertEqual((first["thumb"], first["first_img"]), ("t", "o"))
        self.assertEqual(get_stats()["top_artists"], [["周杰伦", 2], ["Adele", 1]])
        self.assertEqual(run_search({"sort": "artist"})[0][-1]["tid"], 3)


class ClassifierTest(unittest.TestCase):
    def test_dictionary(self):
        words = load_dict()
        for name, attrs in words.items():
            self.assertIn(attrs["gender"], llm.SINGER_TYPES, name)
            self.assertIn(attrs["region"], llm.REGIONS, name)
            self.assertIn(attrs.get("name", name), words, name)

    def test_alias(self):
        got = classify("鄧紫棋 啟示錄")
        self.assertEqual((got["matched"], got["singer_type"], got["region"]),
                         ("邓紫棋", "女歌手", "港澳台"))
        self.assertEqual(classify("Lisa Ono 小野麗莎")["matched"], "小野丽莎")  # 不再误判成 LiSA
        self.assertEqual([canonical_name(n) for n in ("taylor swift", "霉霉", "没收录的人")],
                         ["Taylor Swift", "Taylor Swift", "没收录的人"])

    def test_english_names_need_boundary(self):
        for title in ("Premium Masters", "Shadow 原声", "Steam 原声", "Bandcamp 淘碟"):
            self.assertEqual(classify(title)["singer_type"], "未知", title)
        for title, name in [("IU新专辑", "IU"), ("【Ado】狂言", "Ado"), ("S.H.E精选", "S.H.E"),
                            ("(G)I-DLE 全集", "(G)I-DLE")]:
            self.assertEqual(classify(title)["matched"], name)
        self.assertEqual(classify("Rock Band 合集")["singer_type"], "组合")


class FakeResp:
    def __init__(self, status=200, body=b"", headers=None, data=None):
        self.status_code, self.body, self.data = status, body, data
        self.headers = headers or {}
        self.ok, self.text = status < 400, str(data)
        self.is_redirect = "Location" in self.headers

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def raise_for_status(self):
        if not self.ok:
            raise app.requests.HTTPError(str(self.status_code))

    def iter_content(self, size):
        yield self.body

    def json(self):
        return self.data


class WebTest(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(app, "IMG_CACHE", self.tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = app.app.test_client()

    def img(self, src, *responses):
        with mock.patch.object(app.requests, "get", side_effect=responses) as get:
            resp = self.client.get("/img", query_string={"src": src})
            resp.get_data()
            resp.close()
        return resp, get.call_count

    def test_image_proxy_rejects_other_hosts(self):
        for src in ("http://127.0.0.1:8099/x.html", "http://192.168.1.1/", "file:///etc/passwd",
                    "http://evil.com/a.baidu.com/x.jpg", "http://evilbaidu.com/x.jpg",
                    "http://evil.com\\@imgsrc.baidu.com/x.jpg", "http://a@imgsrc.baidu.com/x.jpg",
                    "http://imgsrc.baidu.com:8080/x.jpg", "http://imgsrc.baidu.com\n.evil.com/x"):
            resp, calls = self.img(src)
            self.assertEqual((resp.status_code, calls), (400, 0), src)

    def test_image_proxy_checks_redirect_and_content(self):
        src = "http://tiebapic.baidu.com/forum/pic/item/a.html"
        bad = FakeResp(302, headers={"Location": "http://192.168.1.1/admin"})
        self.assertEqual(self.img(src, bad)[0].status_code, 502)
        self.assertEqual(self.img(src, FakeResp(body=b"<script>1</script>"))[0].status_code, 502)
        hop = FakeResp(302, headers={"Location": "https://imgsrc.baidu.com/b.jpg"})
        resp, calls = self.img(src, hop, FakeResp(body=JPEG))
        self.assertEqual((resp.status_code, resp.mimetype, calls), (200, "image/jpeg", 2))
        self.assertEqual(resp.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.img(src)[1], 0)  # 第二次走缓存
        self.assertEqual([f for f in os.listdir(self.tmp.name) if f.endswith(".tmp")], [])

    def test_csv_formula_escaped(self):
        self.add(1, '=HYPERLINK("http://evil/")', content="+1")
        text = self.client.get("/export").get_data(as_text=True)
        self.assertIn("\"'=HYPERLINK", text)
        self.assertIn("'+1", text)


class UpdateTest(Base):
    def setUp(self):
        super().setUp()
        self.updater = updater.Updater()
        patcher = mock.patch.object(app, "updater", self.updater)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = app.app.test_client()

    def fake_site(self, count, threads=None):
        now = int(time.time())
        page = threads or (lambda pn: Threads(
            [Thread(title="a", tid=i, pid=i, create_time=now - i, contents=fill(Contents_t(), "x"))
             for i in range(1, count + 1)], Page_t(has_more=False)))
        client = type("C", (FakeClient,), {"threads": staticmethod(page),
                                           "posts": staticmethod(lambda tid: ok_posts())})
        parser = crawler.build_parser()
        parser.set_defaults(sleep_min=0.02, sleep_max=0.02)
        for patcher in (mock.patch.object(aiotieba, "Client", client),
                        mock.patch.object(crawler, "build_parser", return_value=parser),
                        mock.patch("builtins.print")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def wait(self, until=lambda s: s["state"] != "running"):
        for _ in range(500):
            status = self.client.get("/api/update").get_json()
            if until(status):
                return status
            time.sleep(0.01)
        self.fail(f"等待超时: {status}")

    def start(self, mode, **kw):
        return self.client.post("/api/update", json={"mode": mode}, **kw)

    def test_full_update(self):
        self.fake_site(5)
        self.assertIsNone(self.client.get("/api/update").get_json()["last_update"])
        self.assertEqual(self.start("full").status_code, 202)
        self.assertEqual(self.start("fast").status_code, 409)  # 不能重复开始
        self.wait(lambda s: s.get("phase") == "detail" and s["total"] == 5)
        status = self.wait()
        self.assertEqual((status["state"], status["new"], status["ok"], status["done"]),
                         ("done", 5, 5, 5))
        self.assertAlmostEqual(status["last_update"], time.time(), delta=5)
        self.assertEqual(self.start("fast").status_code, 202)  # 结束后可以再次开始
        self.assertEqual(self.wait()["new"], 0)

    def test_stop_keeps_progress(self):
        self.fake_site(200)
        self.start("full")
        self.wait(lambda s: s.get("done", 0) >= 2)
        self.client.post("/api/update/stop")
        self.assertEqual(self.wait()["state"], "stopped")
        con = db.get_db()
        total, detail = con.execute("SELECT COUNT(*), SUM(has_detail) FROM posts").fetchone()
        con.close()
        self.assertEqual(total, 200)
        self.assertTrue(2 <= detail < 200)
        with crawler.crawl_lock():  # 停止后锁已释放
            pass

    def test_errors_are_reported(self):
        self.fake_site(0, lambda pn: failed(Threads, aiohttp.ClientError("断网")))
        self.start("full")
        status = self.wait()
        self.assertEqual(status["state"], "error")
        self.assertIn("断网", status["error"])
        self.assertIsNone(status["last_update"])
        with crawler.crawl_lock():  # 模拟命令行窗口正在抓取
            self.start("fast")
            self.assertIn("另一个抓取正在运行", self.wait()["error"])

    def test_rejects_cross_site_and_bad_mode(self):
        with mock.patch.object(self.updater, "start") as start:
            resp = self.start("full", headers={"Origin": "https://evil.example"})
            self.assertEqual(resp.status_code, 403)
            self.assertEqual(self.start("rm -rf").status_code, 400)
            self.assertEqual(self.client.post("/api/update", json=[1]).status_code, 400)
            start.assert_not_called()
        self.add(1, "a")
        same = {"Origin": "http://localhost"}
        self.assertEqual(self.client.post("/api/fav/1", headers=same).status_code, 200)


class LlmTest(Base):
    def run_main(self, responses, *argv):
        out = io.StringIO()
        with mock.patch.object(llm.requests, "post", side_effect=responses) as post, \
                mock.patch.object(llm, "API_KEY", "k"), \
                mock.patch.object(llm.time, "sleep"), \
                mock.patch.object(sys, "argv", ["x", *argv]), contextlib.redirect_stdout(out):
            llm.main()
        return post.call_count, out.getvalue()

    @staticmethod
    def reply(text):
        return FakeResp(data={"choices": [{"message": {"content": text}}]})

    def test_unknown_not_resent(self):
        self.add(1, "求推荐耳机")
        self.add(2, "蔡琴 渡口")
        text = ('{"results": ["oops", {"tid": 1, "singer_type": "未知", "region": "未知"},'
                ' {"tid": "2", "singer_type": "女歌手", "region": "港澳台"},'
                ' {"tid": 99, "singer_type": "组合", "region": "欧美"}]}')
        self.assertEqual(self.run_main([self.reply(text)])[0], 1)
        two = self.row(2)
        self.assertEqual((two["singer_type"], two["llm_region"]), ("女歌手", "港澳台"))
        self.assertEqual(self.run_main([])[0], 0)
        self.assertEqual(self.run_main([self.reply('{"results": []}')], "--retry")[0], 1)

    def test_artist_names(self):
        self.add(1, "七里香 无损")
        self.add(2, "求推荐耳机")
        self.add(3, "女声 试音碟 国语", singer_type="女歌手", region="内地")
        text = ('{"results": [{"tid": 1, "singer_type": "女歌手", "region": "欧美", "artist": "周傑倫"},'
                ' {"tid": 2, "singer_type": "未知", "region": "未知", "artist": "未知"},'
                ' {"tid": 3, "artist": "不该收到"}]}')
        self.run_main([self.reply(text)])
        one, two, three = self.row(1), self.row(2), self.row(3)
        # 统一成词典写法，类型和地区以词典为准
        self.assertEqual((one["llm_artist"], one["singer_type"], one["region"]),
                         ("周杰伦", "男歌手", "港澳台"))
        self.assertEqual((two["llm_artist"], three["llm_artist"]), ("", None))
        with mock.patch.object(llm, "classify_batch", return_value={}) as batch:
            self.run_main([], "--artists")
        self.assertEqual([r[0] for r in batch.call_args[0][1]], [3])  # 识别过的不重复发送

    def test_auth_error_stops_with_reason(self):
        for i in range(60):
            self.add(i + 1, "求推荐耳机")
        with self.assertRaises(SystemExit) as cm:
            self.run_main([FakeResp(401, data="invalid api key")])
        self.assertIn("invalid api key", str(cm.exception))

    def test_rate_limit_retried_and_json_mode_fallback(self):
        self.add(1, "蔡琴 渡口")
        good = self.reply('{"results": [{"tid": 1, "singer_type": "女歌手", "region": "港澳台"}]}')
        calls, _ = self.run_main([
            FakeResp(429, headers={"Retry-After": "1"}),
            FakeResp(400, data="response_format not supported"), good])
        self.assertEqual((calls, self.row(1)["region"]), (3, "港澳台"))


if __name__ == "__main__":
    unittest.main()
