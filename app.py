# -*- coding: utf-8 -*-
"""
本地检索服务：现代 Web 界面 + JSON API

用法: 先运行 crawler.py 入库，然后
  python app.py
  浏览器打开 http://127.0.0.1:5000

API:
  GET  /api/posts?q=&artist=&singer_type=&region=&period=&fav=&sort=&page=  帖子列表
                                      sort: new/old/reply/hot/artist
  GET  /api/post/<tid>                                        帖子详情
  GET  /api/stats                                             统计仪表盘
  POST /api/fav/<tid>                                         切换收藏
  POST /api/read/<tid>                                        标记已读（{"read": false} 撤销）
  GET  /api/update                                            更新进度与上次更新时间
  POST /api/update                                            开始更新（{"mode": "fast" 或 "full"}）
  POST /api/update/stop                                       停止更新
  GET  /img?src=...                                           贴吧图片代理（绕防盗链）
  GET  /export?...                                            按当前筛选与排序导出 CSV
"""
import csv
import hashlib
import io
import os
import re
import tempfile
import time
from urllib.parse import urljoin, urlsplit

import requests
from flask import (Flask, abort, jsonify, request, Response,
                   send_from_directory)

from db import get_db
from search import PER_PAGE, enrich, run_search, get_stats, parse_images
from updater import MODES, Updater

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
IMG_CACHE = os.path.join(BASE_DIR, "images")
os.makedirs(IMG_CACHE, exist_ok=True)

# 图片代理只访问百度图床，否则任意网页都能借本服务读取用户的内网地址
IMG_HOSTS = ("baidu.com", "bdimg.com", "bdstatic.com")
IMG_MAX_BYTES = 40 * 1024 * 1024
IMG_MAX_REDIRECTS = 3
IMG_MAX_AGE = 30 * 86400  # 同一链接的图片不会变，让浏览器缓存 30 天，翻页时不再重复请求
IMG_EXTS = (".jpg", ".png", ".gif", ".webp", ".bmp", ".jpeg")  # .jpeg 为 V1.0 的旧缓存

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["JSON_AS_ASCII"] = False
updater = Updater()


@app.before_request
def reject_cross_site_post():
    """别的网站也能让浏览器向 127.0.0.1 发 POST，这里只接受本页面发出的。"""
    origin = request.headers.get("Origin")
    if request.method == "POST" and origin and urlsplit(origin).netloc != request.host:
        abort(403, "只接受本页面发出的操作")


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/api/posts")
def api_posts():
    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1
    rows, total = run_search(request.args, offset=(page - 1) * PER_PAGE)
    pages = (total + PER_PAGE - 1) // PER_PAGE
    return jsonify({
        "rows": enrich(rows, snippet_len=160),
        "total": total,
        "page": page,
        "pages": pages,
        "per_page": PER_PAGE,
    })


@app.route("/api/post/<int:tid>")
def api_post(tid):
    db = get_db()
    row = db.execute("SELECT * FROM posts WHERE tid=?", (tid,)).fetchone()
    db.close()
    if row is None:
        return jsonify({"error": "not found"}), 404
    data = enrich([row], snippet_len=100000, with_content=True)[0]
    data["images"] = parse_images(row["images"])
    return jsonify(data)


@app.route("/api/stats")
def api_stats():
    return jsonify(get_stats())


def update_status():
    db = get_db()
    row = db.execute("SELECT value FROM meta WHERE key='last_update'").fetchone()
    db.close()
    return {**updater.status(), "now": time.time(),
            "last_update": int(row["value"]) if row else None}


@app.route("/api/update")
def api_update_status():
    return jsonify(update_status())


@app.route("/api/update", methods=["POST"])
def api_update_start():
    body = request.get_json(silent=True)
    mode = body.get("mode") if isinstance(body, dict) else None
    if mode not in MODES:
        return jsonify({"error": "mode 应为 fast 或 full"}), 400
    started = updater.start(mode)
    return jsonify(update_status()), 202 if started else 409


@app.route("/api/update/stop", methods=["POST"])
def api_update_stop():
    updater.stop()
    return jsonify(update_status())


@app.route("/api/fav/<int:tid>", methods=["POST"])
def api_fav(tid):
    db = get_db()
    cur = db.execute("UPDATE posts SET fav = 1 - fav WHERE tid=?", (tid,))
    db.commit()
    fav = db.execute("SELECT fav FROM posts WHERE tid=?", (tid,)).fetchone()
    db.close()
    if fav is None:
        return jsonify({"error": "not found"}), 404
    return jsonify({"tid": tid, "fav": bool(fav[0]), "changed": cur.rowcount > 0})


@app.route("/api/read/<int:tid>", methods=["POST"])
def api_read(tid):
    """标记已读；POST {"read": false} 可撤销。"""
    body = request.get_json(silent=True) or {}
    raw = str(body.get("read", True)).strip().lower()
    val = 0 if raw in ("0", "false", "no", "off") else 1
    db = get_db()
    cur = db.execute("UPDATE posts SET is_read=? WHERE tid=?", (val, tid))
    db.commit()
    row = db.execute("SELECT is_read FROM posts WHERE tid=?", (tid,)).fetchone()
    db.close()
    if row is None:
        return jsonify({"error": "not found"}), 404
    return jsonify({"tid": tid, "read": bool(row[0]), "changed": cur.rowcount > 0})


def is_allowed_image_url(url: str) -> bool:
    """只放行百度图床。写法从严：不接受端口、账号、反斜杠，避免与 requests 的解析结果不一致。"""
    m = re.fullmatch(r"https?://([a-z0-9.-]+)/[^\\\s]*", url, re.IGNORECASE)
    if m is None:
        return False
    host = m.group(1).lower()
    return any(host == h or host.endswith("." + h) for h in IMG_HOSTS)


def image_ext(data: bytes):
    """按文件头判断图片类型，不信任网址后缀和响应头；不是图片返回 None。"""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"BM"):
        return ".bmp"
    return None


def fetch_image(url: str) -> bytes:
    """下载图片。重定向逐跳检查域名，超过大小上限即中止。"""
    for _ in range(IMG_MAX_REDIRECTS + 1):
        if not is_allowed_image_url(url):
            raise ValueError("目标不是百度图床")
        with requests.get(
            url, headers={"Referer": "https://tieba.baidu.com/", "User-Agent": UA},
            timeout=15, stream=True, allow_redirects=False,
        ) as resp:
            if resp.is_redirect:
                url = urljoin(url, resp.headers["Location"])
                continue
            resp.raise_for_status()
            data = bytearray()
            for chunk in resp.iter_content(64 * 1024):
                data += chunk
                if len(data) > IMG_MAX_BYTES:
                    raise ValueError("图片过大")
            return bytes(data)
    raise ValueError("重定向次数过多")


def send_image(name: str):
    resp = send_from_directory(IMG_CACHE, name, max_age=IMG_MAX_AGE)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@app.route("/img")
def img_proxy():
    """贴吧图片有 Referer 防盗链，通过本地代理转发并缓存到 images/ 目录。"""
    src = request.args.get("src", "")
    if not is_allowed_image_url(src):
        abort(400, "只支持百度图床的图片地址")
    key = hashlib.md5(src.encode()).hexdigest()
    for ext in IMG_EXTS:
        if os.path.exists(os.path.join(IMG_CACHE, key + ext)):
            return send_image(key + ext)
    try:
        data = fetch_image(src)
    except (requests.RequestException, ValueError) as e:
        abort(502, f"图片获取失败: {e}")
    ext = image_ext(data)
    if ext is None:
        abort(502, "图片获取失败: 返回的不是图片")
    # 先写临时文件再改名，避免并发请求读到写了一半的图片
    fd, tmp = tempfile.mkstemp(dir=IMG_CACHE, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, os.path.join(IMG_CACHE, key + ext))
    except OSError:
        os.unlink(tmp)
        raise
    return send_image(key + ext)


def csv_safe(value):
    """以 = + - @ 等开头的文本会被 Excel 当成公式执行，前面加单引号使其按文本显示。"""
    text = str(value or "")
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


@app.route("/export")
def export_csv():
    rows, _ = run_search(request.args, limit=100000, offset=0)
    buf = io.StringIO()
    buf.write("\ufeff")  # Excel 识别 UTF-8 用
    writer = csv.writer(buf)
    writer.writerow(["标题", "链接", "作者", "发布时间", "艺人", "歌手类型", "地区",
                     "回复数", "收藏", "图片数", "内容摘要", "楼主回复"])
    for r in enrich(rows, snippet_len=500, with_content=True):
        writer.writerow([
            csv_safe(r["title"]), r["url"], csv_safe(r["author"]), r["time_str"],
            csv_safe(r["artist"]), r["singer_type"], r["region"],
            "" if r["reply_num"] is None else r["reply_num"], "是" if r["fav"] else "",
            r["img_count"], csv_safe((r.get("content") or "")[:500]),
            csv_safe((r.get("lz_replies") or "")[:500]),
        ])
    return Response(
        buf.getvalue(), mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=hires_posts.csv"},
    )


if __name__ == "__main__":
    print("检索界面: http://127.0.0.1:5000 （Ctrl+C 退出）")
    app.run(host="127.0.0.1", port=5000, debug=False)
