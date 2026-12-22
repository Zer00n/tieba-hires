# -*- coding: utf-8 -*-
"""数据库层：SQLite 建库、FTS5 全文索引与触发器。无第三方依赖，可独立测试。"""
import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "hires.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    tid          INTEGER PRIMARY KEY,      -- 帖子ID
    title        TEXT NOT NULL,            -- 标题
    url          TEXT NOT NULL,            -- 可点击跳转的帖子链接
    author       TEXT,                     -- 楼主
    post_time    INTEGER,                 -- 发布时间(Unix秒)
    content      TEXT,                     -- 首楼正文
    images       TEXT,                     -- 首楼图片链接(JSON数组)
    singer_type  TEXT DEFAULT '未知',      -- 男歌手/女歌手/组合/未知
    region       TEXT DEFAULT '未知',      -- 内地/港澳台/日韩/欧美/其他/未知
    matched_name TEXT,                     -- 词典命中的歌手名
    fav          INTEGER DEFAULT 0,       -- 是否收藏
    is_read      INTEGER DEFAULT 0,       -- 是否已阅读（打开过详情）
    has_detail   INTEGER DEFAULT 0,       -- 是否已抓取正文
    crawled_at   TEXT                      -- 入库时间
);
CREATE INDEX IF NOT EXISTS idx_posts_time ON posts(post_time DESC);
CREATE INDEX IF NOT EXISTS idx_posts_type  ON posts(singer_type, region);

CREATE VIRTUAL TABLE IF NOT EXISTS posts_fts USING fts5(
    title, content, content='posts', content_rowid='tid'
);
CREATE TRIGGER IF NOT EXISTS posts_fts_ai AFTER INSERT ON posts BEGIN
    INSERT INTO posts_fts(rowid, title, content) VALUES (new.tid, new.title, new.content);
END;
CREATE TRIGGER IF NOT EXISTS posts_fts_ad AFTER DELETE ON posts BEGIN
    INSERT INTO posts_fts(posts_fts, rowid, title, content)
    VALUES ('delete', old.tid, old.title, old.content);
END;
CREATE TRIGGER IF NOT EXISTS posts_fts_au AFTER UPDATE OF title, content ON posts BEGIN
    INSERT INTO posts_fts(posts_fts, rowid, title, content)
    VALUES ('delete', old.tid, old.title, old.content);
    INSERT INTO posts_fts(rowid, title, content) VALUES (new.tid, new.title, new.content);
END;
"""


# 老库补列：可重复执行，已存在则跳过
MIGRATIONS = [
    ("posts", "is_read", "INTEGER DEFAULT 0"),
]


def _migrate(db: sqlite3.Connection) -> None:
    for table, column, decl in MIGRATIONS:
        cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            db.commit()


def get_db() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH)
    db.executescript(SCHEMA)
    _migrate(db)
    db.row_factory = sqlite3.Row
    return db
