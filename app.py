# -*- coding: utf-8 -*-
"""
本地检索服务：现代 Web 界面 + JSON API

用法: 先运行 crawler.py 入库，然后
  python app.py
  浏览器打开 http://127.0.0.1:5000

API:
  GET  /api/posts?q=&singer_type=&region=&period=&fav=&page=  帖子列表
  GET  /api/post/<tid>                                        帖子详情
  GET  /api/stats                                             统计仪表盘
  POST /api/fav/<tid>                                         切换收藏
  POST /api/read/<tid>                                        标记已读（{"read": false} 撤销）
  GET  /img?src=...                                           贴吧图片代理（绕防盗链）
  GET  /export?...                                            按当前筛选导出 CSV
"""
import csv
import hashlib
import io
import os

import requests
from flask import (Flask, abort, jsonify, request, Response,
                   send_from_directory)

from db import get_db
from search import PER_PAGE, enrich, run_search, get_stats, parse_images

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
IMG_CACHE = os.path.join(BASE_DIR, "images")
os.makedirs(IMG_CACHE, exist_ok=True)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["JSON_AS_ASCII"] = False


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


@app.route("/img")
def img_proxy():
    """贴吧图片有 Referer 防盗链，通过本地代理转发并缓存到 images/ 目录。"""
    src = request.args.get("src", "")
    if not src.startswith(("http://", "https://")):
        abort(400)
    key = hashlib.md5(src.encode()).hexdigest()
    ext = os.path.splitext(src.split("?")[0])[1][:5] or ".jpg"
    cache = os.path.join(IMG_CACHE, key + ext)
    if not os.path.exists(cache):
        try:
            resp = requests.get(
                src, headers={"Referer": "https://tieba.baidu.com/",
                              "User-Agent": UA}, timeout=15)
            resp.raise_for_status()
            with open(cache, "wb") as f:
                f.write(resp.content)
        except Exception as e:  # noqa: BLE001
            abort(502, f"图片获取失败: {e}")
    return send_from_directory(IMG_CACHE, os.path.basename(cache))


@app.route("/export")
def export_csv():
    rows, _ = run_search(request.args, limit=100000, offset=0)
    buf = io.StringIO()
    buf.write("\ufeff")  # Excel 识别 UTF-8 用
    writer = csv.writer(buf)
    writer.writerow(["标题", "链接", "作者", "发布时间", "歌手类型", "地区",
                     "收藏", "图片数", "内容摘要"])
    for r in enrich(rows, snippet_len=500, with_content=True):
        writer.writerow([
            r["title"], r["url"], r["author"] or "", r["time_str"],
            r["singer_type"], r["region"], "是" if r["fav"] else "",
            r["img_count"], (r.get("content") or "")[:500],
        ])
    return Response(
        buf.getvalue(), mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=hires_posts.csv"},
    )


if __name__ == "__main__":
    print("检索界面: http://127.0.0.1:5000 （Ctrl+C 退出）")
    app.run(host="127.0.0.1", port=5000, debug=False)
