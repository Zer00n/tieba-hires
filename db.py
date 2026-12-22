# -*- coding: utf-8 -*-
"""数据库层：SQLite 建库与老库升级。无第三方依赖，可独立测试。"""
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
    crawled_at   TEXT,                     -- 入库时间
    detail_fails    INTEGER DEFAULT 0,    -- 非网络原因的失败次数（帖子被删等），达到上限后不再重试
    llm_singer_type TEXT,                  -- 大模型给出的歌手类型，重新分类时用来兜底
    llm_region      TEXT,                  -- 大模型给出的地区，重新分类时用来兜底
    llm_tried_at    TEXT,                  -- 大模型处理过的时间，避免重复发送
    reply_num       INTEGER,               -- 回复数，每次抓取列表时更新
    last_time       INTEGER,               -- 最后回复时间(Unix秒)，每次抓取列表时更新
    thumb           TEXT,                  -- 首图的小图链接，用作列表封面
    lz_replies      TEXT,                  -- 楼主在后续楼层的回复（前 30 楼内）
    llm_artist      TEXT                   -- 大模型识别的艺人名；空串表示识别过但没有结果
);
CREATE INDEX IF NOT EXISTS idx_posts_time ON posts(post_time DESC);
CREATE INDEX IF NOT EXISTS idx_posts_type  ON posts(singer_type, region);

CREATE TABLE IF NOT EXISTS meta (          -- 零散的状态，如上次抓取时间
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

# 结构版本号，存在 PRAGMA user_version 里。V1.0 的库为 0。
SCHEMA_VERSION = 4

# 老库补列：已存在则跳过
NEW_COLUMNS = [
    ("is_read", "INTEGER DEFAULT 0"),
    ("detail_fails", "INTEGER DEFAULT 0"),
    ("llm_singer_type", "TEXT"),
    ("llm_region", "TEXT"),
    ("llm_tried_at", "TEXT"),
    ("reply_num", "INTEGER"),
    ("last_time", "INTEGER"),
    ("thumb", "TEXT"),
    ("lz_replies", "TEXT"),
    ("llm_artist", "TEXT"),
]


def _version(db: sqlite3.Connection) -> int:
    return db.execute("PRAGMA user_version").fetchone()[0]


def _migrate(db: sqlite3.Connection) -> None:
    """建库或把老库升级到当前结构。整个过程在一个事务里，失败会完整回滚。"""
    db.executescript(SCHEMA)
    db.execute("BEGIN IMMEDIATE")
    try:
        if _version(db) < SCHEMA_VERSION:  # 等锁期间可能已被另一个进程升级
            cols = {r[1] for r in db.execute("PRAGMA table_info(posts)")}
            for column, decl in NEW_COLUMNS:
                if column not in cols:
                    db.execute(f"ALTER TABLE posts ADD COLUMN {column} {decl}")
            if "llm_region" not in cols:
                # V1.0 没有记录分类来源。词典命中的行 matched_name 必有值，
                # 其余行的已有分类可能来自大模型，先保留下来，避免重新分类时丢失。
                db.execute(
                    "UPDATE posts SET llm_singer_type = NULLIF(singer_type, '未知'),"
                    " llm_region = NULLIF(region, '未知') WHERE matched_name IS NULL"
                )
            # V1.0 的 FTS5 索引查不了连写的中文，已改用 LIKE。索引可由 posts 重建，直接删除。
            for trigger in ("posts_fts_ai", "posts_fts_ad", "posts_fts_au"):
                db.execute(f"DROP TRIGGER IF EXISTS {trigger}")
            db.execute("DROP TABLE IF EXISTS posts_fts")
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        db.commit()
    except BaseException:
        db.rollback()
        raise


def get_db() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH, timeout=15)
    if _version(db) < SCHEMA_VERSION:
        db.execute("PRAGMA journal_mode = WAL")  # 写入数据库文件，设置一次即可；抓取时网页可照常读
        _migrate(db)
    db.row_factory = sqlite3.Row
    return db
