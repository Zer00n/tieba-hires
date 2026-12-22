# -*- coding: utf-8 -*-
"""
标题分类器：从帖子标题推断
  1) 歌手类型 singer_type: 男歌手 / 女歌手 / 组合 / 未知
  2) 地区     region:     内地 / 港澳台 / 日韩 / 欧美 / 其他 / 未知

匹配优先级：
  1. singers.json 歌手词典（可自行扩充，取标题中命中的最长歌手名）
  2. 标题中的关键词正则（如 "女团"、"韩语"、"粤语"、"内地" 等）
"""
import json
import os
import re
from typing import Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DICT_PATH = os.path.join(BASE_DIR, "singers.json")

# 关键词正则（按顺序匹配，先组合后男女，避免 "男团/女团" 被误判为个人）
GENDER_KEYWORDS = [
    ("组合", r"组合|团体|乐队|男团|女团|二人组|三人组|团体组|"
             r"(?<![a-z])(?:band|group|duo|trio|unit|project|team)(?![a-z])"),
    ("男歌手", r"男歌手|男歌姬|男声|小哥哥|男神|男solo|男singer"),
    ("女歌手", r"女歌手|女歌姬|女声|小姐姐|女神|女solo|女singer|歌姬"),
]
REGION_KEYWORDS = [
    ("内地", r"内地|大陆|国产|华语内地|内地歌手|国语"),
    ("港澳台", r"香港|台湾|港澳|港台|港乐|粤语|台语|港圈|台团"),
    ("日韩", r"日本|日系|日语|日文|日剧|j-?pop|东瀛|韩国|韩语|韩文|韩团|韩流|k-?pop|kpop|爱豆|idol"),
    ("欧美", r"欧美|美国|英国|英文|西语|欧陆|美声|西洋"),
    ("其他", r"新加坡|东南亚|马来|泰国|越南|印度|拉美|巴西|非洲"),
]

_dict_cache = None


def load_dict(path: str = DICT_PATH) -> dict:
    """加载歌手词典，支持两种格式：
    1. 扁平: {"周杰伦": {"gender": ..., "region": ...}}
    2. 分组: {"港澳台": {"周杰伦": {...}, ...}}（本仓库默认，按地区分组便于维护）

    分组里的值也可以是字符串，表示别名: {"别名": {"周傑倫": "周杰伦"}}。
    """
    global _dict_cache
    if _dict_cache is None:
        try:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
        except FileNotFoundError:
            raw = {}
        flat, aliases = {}, {}
        for key, value in raw.items():
            if key.startswith("_") or not isinstance(value, dict):
                continue
            if "gender" in value or "region" in value:
                flat[key] = value  # 扁平格式
            else:
                for name, attrs in value.items():  # 分组格式，展平
                    if isinstance(attrs, dict):
                        flat[name] = attrs
                    elif isinstance(attrs, str):
                        aliases[name] = attrs
        for alias, name in aliases.items():
            if name in flat:  # 指向不存在的艺人时忽略
                flat[alias] = {**flat[name], "name": name}
        _dict_cache = flat
    return _dict_cache


def reload_dict():
    """扩充 singers.json 后调用，强制重新加载词典。"""
    global _dict_cache
    _dict_cache = None
    return load_dict()


def _match_keyword(title: str, rules) -> Optional[str]:
    for label, pattern in rules:
        if re.search(pattern, title, re.IGNORECASE):
            return label
    return None


def canonical_name(name: str) -> str:
    """把艺人名统一成词典里的写法（忽略大小写，识别别名）；词典里没有则原样返回。"""
    for key, attrs in load_dict().items():
        if key.lower() == name.lower():
            return attrs.get("name", key)
    return name


def _name_in_title(name: str, title: str) -> bool:
    """歌手名是否出现在标题里（两者都已转小写）。

    英文名要求前后不是字母数字，避免 Premium 命中 IU、Shadow 命中 Ado。
    不能用 \\b：Python 把汉字也算作单词字符，"IU新专辑" 会漏掉。
    """
    if name not in title:
        return False
    if not name.isascii():
        return True
    return re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", title) is not None


def classify(title: str) -> dict:
    """对单个标题分类，返回 {singer_type, region, matched}"""
    title = (title or "").strip()
    singer_type, region, matched = "未知", "未知", None

    # 1) 词典匹配：取命中的最长歌手名
    lower = title.lower()
    best = None
    for name, attrs in load_dict().items():
        if _name_in_title(name.lower(), lower):
            if best is None or len(name) > len(best):
                best = name
    if best:
        attrs = load_dict()[best]
        singer_type = attrs.get("gender", "未知")
        region = attrs.get("region", "未知")
        matched = attrs.get("name", best)  # 命中别名时记录规范名

    # 2) 关键词兜底（词典没命中，或词典只给出了一部分）
    if singer_type == "未知":
        singer_type = _match_keyword(title, GENDER_KEYWORDS) or "未知"
    if region == "未知":
        region = _match_keyword(title, REGION_KEYWORDS) or "未知"

    return {"singer_type": singer_type, "region": region, "matched": matched}


if __name__ == "__main__":
    # 简单自测
    samples = [
        "【Hi-Res】周杰伦 七里香 整轨",
        "蔡依林 新专辑 无损",
        "韩国女团 aespa 新专",
        "五月天 演唱会现场",
        "分享一个内地男歌手合集",
        "Taylor Swift 1989 Hi-Res",
    ]
    for s in samples:
        print(s, "->", classify(s))
