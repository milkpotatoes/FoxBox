#!/usr/bin/env python3
"""Probe how many FoxBox icon-manifest bundles could map to Simple Icons slugs.

Strategy: for each bundle, generate candidate slugs from
  (a) bundle tail / middle tokens,
  (b) known brand -> English-name dictionary (Chinese app names),
  (c) slugified dictionary names,
then exact-match against the Simple Icons data file (_data/simple-icons.json).

Usage: python3 scripts/probe-simple-icons.py <simple-icons.json> [manifest.json]
"""
import json
import re
import sys
import unicodedata
from pathlib import Path

# Chinese/brand -> English brand names used by Simple Icons
BRAND_EN = {
    "支付宝": ["alipay"], "高德地图": ["amap", "autonavi"], "高德": ["amap"],
    "百度地图": ["baidumap", "baidu maps"], "百度输入法": ["baidu"], "百度": ["baidu"],
    "中国国航": ["air china"], "国航": ["air china"],
    "中国农业银行": ["abc", "agricultural bank of china"],
    "中国银行": ["bank of china"], "工商银行": ["icbc"], "建设银行": ["ccb"],
    "交通银行": ["bank of communications"], "邮储银行": ["postal savings bank of china"],
    "浦发银行": ["spdb", "shanghai pudong development bank"],
    "招商银行": ["china merchants bank"], "民生银行": ["minsheng bank"],
    "兴业银行": ["industrial bank co", "ib"], "平安": ["ping an", "pingan"],
    "网易云音乐": ["netease cloud music", "netease"],
    "阿里巴巴": ["alibaba"], "淘宝": ["taobao"], "天猫": ["tmall"],
    "京东": ["jd", "jayde"], "美团": ["meituan"], "大众点评": ["dianping"],
    "抖音": ["tiktok", "douyin"], "快手": ["kwai", "kuaishou"],
    "微信": ["wechat"], "QQ": ["qq"], "微博": ["sina weibo", "sina"],
    "小红书": ["xiaohongshu", "red"], "哔哩哔哩": ["bilibili"],
    "大麦": ["damai"], "贝壳找房": ["beike", "lianjia"], "安居客": ["anjuke"],
    "央广网": ["cnr"], "驾考宝典": ["jiakao"], "携程": ["ctrip", "tripcom"],
    "去哪儿": ["qunar"], "同程": ["ly"], "飞猪": ["fliggy"],
    "滴滴": ["didimos", "didi"], "货拉拉": ["lalamove"], "顺丰": ["sf", "sf express"],
    "中通": ["ztok"], "圆通": ["yto"], "韵达": ["yunda"], "申通": ["sotc"],
    "中国移动": ["china mobile"], "中国联通": ["china unicom"], "中国电信": ["china telecom"],
    "华为商城": ["vmall"], "芒果TV": ["mgtv", "hunan satellite tv"],
    "三六零": ["360"], "搜狗": ["sogou"], "讯飞": ["iflytek"], "WPS": ["wps"],
    "钉钉": ["dingtalk"], "飞书": ["lark"], "企业微信": ["wecom"],
    "腾讯会议": ["wemeet"], "腾讯视频": ["tencent video", "v.qq"],
    "QQ音乐": ["qqmusic", "tencent"], "王者荣耀": ["honor of kings"],
    "原神": ["genshin"], "崩坏": ["miHoYo"], "三国志": ["sanguozhi"],
    "米游社": ["mihoyo"], "得物": ["dewu", "poizon"], "闲鱼": ["xianyu"],
    "盒马": ["hema"], "饿了么": ["eleme"], "瑞幸": ["luckin coffee"],
    "星巴克": ["starbucks"], "麦当劳": ["mcdonalds"], "肯德基": ["kfc"],
    "必胜客": ["pizzahut"], "茶百道": ["chabaidao"], "蜜雪": ["mixue"],
    "喜茶": ["heytea"], "奈雪": ["nayuki"], "绝味": ["juewei"],
    "海底捞": ["haidilao"], "携程金融": ["ctrip"],
}

def slugify(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s

def main() -> None:
    si_path = Path(sys.argv[1])
    mf_path = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(
        "/mnt/data/Projects/icon-assets/manifest.json")
    data = json.loads(si_path.read_text())
    slugs = {slugify(i["title"]) for i in data["icons"]}
    titles = {i["title"].lower(): slugify(i["title"]) for i in data["icons"]}

    manifest = json.loads(mf_path.read_text())["entries"]
    hits, misses = {}, {}
    for b, meta in sorted(manifest.items()):
        app = meta.get("app_name", "")
        cands = []
        for t in re.split(r"[.\-_]+", b):
            if len(t) > 2 and t.lower() not in {
                    "com", "net", "org", "cn", "hos", "hm", "hmos", "app", "client",
                    "release", "personal", "mobile", "harmony", "harmonynext"}:
                cands.append(slugify(t))
        for key, ens in BRAND_EN.items():
            if key and (key in app or key.lower() in b.lower()):
                cands.extend(slugify(e) for e in ens)
        matched = next((c for c in cands if c in slugs), None)
        if matched is None:  # try title exact
            for c in cands:
                if c in titles:
                    matched = titles[c]
                    break
        if matched:
            hits[b] = (app, matched)
        else:
            misses[b] = app

    print(f"total: {len(manifest)}  hit: {len(hits)}  miss: {len(misses)}")
    print("\n=== HITS (bundle -> slug) ===")
    for b, (app, s) in hits.items():
        print(f"  {b}  [{app}]  -> {s}")
    print("\n=== MISSES ===")
    for b, app in misses.items():
        print(f"  {b}  [{app}]")

if __name__ == "__main__":
    main()
