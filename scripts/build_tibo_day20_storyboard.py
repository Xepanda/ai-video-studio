#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/build_tibo_day20_storyboard.py
把 CDP 实采的 Day 20 推文 + 评论区热评 + 热评配图, 组装成生产级分镜契约。

数据来源 (全部真实, 无编造):
  - 原帖/自回复: scripts/x_fetcher.py (FxTwitter API)
  - 评论区热评: CDP 直连 Chrome 的 X 会话页, 排序切到 "Likes" 后增量采集
    (out/x_hot.json, 102 条真实推文)
  - 热评配图: pbs.twimg.com 真实图片, 落盘至 public/images/tibo_hot_*.jpg

输出: content/scripts/tibo_day20_rest_reset.json
"""

import os
import json
from datetime import datetime, timezone

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOT_RAW = os.path.join(PROJECT_ROOT, "out", "x_hot.json")
OUT_SCRIPT = os.path.join(PROJECT_ROOT, "content", "scripts", "tibo_day20_rest_reset.json")
TWEET_FILE = os.path.join(PROJECT_ROOT, "content", "scripts", "tibo_day20_tweet.json")

# 精选热评: (handle, 最低赞数) —— 取"高赞 + 梗感"兼顾的评论区代表
PICKS = [
    ("@snowy_smile_", 100),   # 179 赞: 时区数学梗 (配图: 全球时区重置表)
    ("@alexmichaelio", 50),   # 66 赞: Day 20 updated (配图)
    ("@HuntlerX", 30),        # 40 赞: 直接要 banked reset
    ("@ishuagra02", 30),      # 36 赞: 招人推特互怼梗 (配图)
    ("@Agent_Joby", 5),       # 6 赞: Thought you said reset and reset lol
]


def parse_time(ts: str) -> datetime:
    """解析 X DOM 的 time[datetime] (形如 2026-10-25T04:12:33.000Z)。"""
    return datetime.strptime(ts.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S.%f%z")


def relative_label(then: datetime, now: datetime) -> str:
    """相对时间标签 (与 X 展示口径一致: m / h)。"""
    minutes = max(1, int((now - then).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h"


def main():
    with open(HOT_RAW, "r", encoding="utf-8") as f:
        raw = json.load(f)
    payload = json.loads(raw["value"]) if isinstance(raw.get("value"), str) else raw
    # CDP eval 返回 {total, top:[...]} —— 取已按点赞降序的 top 数组
    tweets = payload.get("top") if isinstance(payload, dict) else payload
    by_id = {t["id"]: t for t in tweets}

    # 原帖时间锚点 (评论时间的参照基准)
    tweet_anchor = parse_time("2026-10-25T03:39:31.000Z")

    comments = []
    for handle, min_likes in PICKS:
        cand = next(
            (t for t in tweets if t.get("handle") == handle and (t.get("likes") or 0) >= min_likes),
            None,
        )
        if not cand:
            print(f"⚠️ 未命中热评: {handle} (阈值 {min_likes}), 已跳过")
            continue
        try:
            ts = parse_time(cand["time"])
            ago = relative_label(ts, tweet_anchor)
        except Exception:
            ago = "1h"
        content = (cand.get("content") or "").strip()
        if not content:
            content = "（图片梗）"
        comments.append({
            "author": handle.lstrip("@"),
            "content": content,
            "likes": cand.get("likes") or 0,
            "timeAgo": ago,
            "avatarText": handle.lstrip("@")[:1].upper(),
        })

    with open(TWEET_FILE, "r", encoding="utf-8") as f:
        tweet_scene = json.load(f)
    tweet = tweet_scene["tweet"]

    storyboard = {
        "project": "tibo_day20_rest_reset",
        "title": "连更十九天，他今天只发了四个字",
        "theme": "editorial-paper-light",
        "engine": "edge_tts",
        "voice": "zh-CN-YunxiNeural",
        "fps": 30,
        "source": {
            "generatedBy": "scripts/build_tibo_day20_storyboard.py",
            "tweetId": tweet_scene["tweet"]["source"] and "2114200152701575656",
            "tweetUrl": "https://x.com/thsottiaux/status/2114200152701575656",
            "tweetCreatedAt": "Sun Oct 25 03:39:31 +0000 2026",
            "selfReplyUrl": "https://x.com/thsottiaux/status/2114200291319124163",
            "commentsCollected": len(tweets),
            "commentsSelected": len(comments),
            "commentsSource": "CDP 直连 Chrome 的 X 会话页 (排序 Likes) 增量采集",
            "memeAssets": [
                "images/tibo_hot_snowy_timezone.jpg",
                "images/tibo_hot_alex_day20.jpg",
                "images/tibo_hot_ishu_reset.jpg",
                "images/tibo_hot_aisen_meme.jpg",
                "images/tibo_hot_chris_thanks.jpg",
            ],
            "mediaNote": "原帖与自回复无媒体; 评论区热评含 5 张真实配图 (pbs.twimg.com 原图下载), 已落盘 public/images/",
        },
        "scenes": [
            {
                "id": "scene_01",
                "type": "HookCounter",
                "title": "连更 19 天后，他只发了 4 个字",
                "text": "连更十九天之后，他今天只发了四个字。",
                "category": "AI 前线 · X 动态",
                "hookCounter": {
                    "bigText": "4 个字",
                    "title": "连更 19 天后，他只写了 4 个字",
                    "badge": "3 秒钩子",
                    "progress": {"current": 20, "total": 28, "label": "28 天挑战进度"},
                    "accent": "#e11d48",
                    "kicker": "Day 20/ Rest and reset —— 全网等更新，他先下了班",
                    "category": "AI 前线 · X 动态",
                },
                "estimatedDuration": 4,
            },
            {
                "id": "scene_02",
                "type": "TweetEmbed",
                "title": "Day 20 原帖",
                "text": "原帖就这么短。三十秒后他又补了一句：重置会在太平洋时间午夜之前生效。说好的大动作，原来是一次深呼吸。",
                "tweet": {
                    "authorName": tweet["authorName"],
                    "authorHandle": tweet["authorHandle"],
                    "avatarUrl": tweet["avatarUrl"],
                    "isVerified": False,
                    "content": tweet["content"],
                    "highlightWords": ["Rest and reset"],
                    "timeAgo": tweet.get("timeAgo", "1h"),
                    "metrics": tweet.get("metrics"),
                    "source": tweet.get("source", "fxtwitter_api"),
                },
                "estimatedDuration": 13,
            },
            {
                "id": "scene_03",
                "type": "CommentThread",
                "title": "评论区比正文更热闹",
                "text": "评论区炸了。有人做了张表，把午夜前重置换算成全球时区；有人吐槽，每次都得重做一遍时区数学；还有人起哄：说好的重置两次，结果是重置加休息。",
                "commentThread": {
                    "comments": comments,
                    "title": "评论区热评",
                    "category": "REALTIME REPLIES",
                },
                "estimatedDuration": 14,
            },
            {
                "id": "scene_04",
                "type": "WebBrowserMockup",
                "title": "最高赞热评：一张全球时区表",
                "text": "最高赞的那条，是一张表。洛杉矶一点、伦敦八点、北京下午四点，八个字的推文，硬是逼出了一张覆盖十八个时区的对照表。",
                "browser": {
                    "url": "x.com/thsottiaux/status/2114203238828519913",
                    "image": "images/tibo_hot_snowy_timezone.jpg",
                },
                "badge": "179 赞热评",
                "pill": "评论区梗图",
                "highlights": [
                    {"label": "热评点赞", "value": "179", "color": "#38bdf8"},
                    {"label": "覆盖时区", "value": "18", "color": "#a855f7"},
                    {"label": "原帖字数", "value": "4", "color": "#10b981"},
                ],
                "estimatedDuration": 11,
            },
            {
                "id": "scene_05",
                "type": "BinaryBento",
                "title": "规则与答案",
                "text": "他的二十八天挑战写得明明白白：每天要么发布一项明显改进，要么来一次全面重置。二十天过去，他第一次没有选进步，而是选了休息。紧绷的承诺里，他给自己留了一个呼吸的口子。",
                "binaryBento": {
                    "leftCard": {"title": "二十八天的规则", "desc": "每天要么发布一项明显改进，要么来一次全面重置——没有中间选项"},
                    "rightCard": {"title": "第二十天的答案", "desc": "他选了重置，也选了休息。会停顿的人，才跑得完长跑"},
                },
                "estimatedDuration": 14,
            },
            {
                "id": "scene_06",
                "type": "MinimalHeadline",
                "inverted": True,
                "title": "工具是工具，人是人",
                "text": "还有网友说，希望挑战结束的时候别太舍不得。这个占据全 X 主页访问量榜首的人，恰恰最清楚什么时候该下线。关注我，看见更多 AI 一线的人情味。",
                "category": "总结",
                "highlightWords": ["下线"],
                "estimatedDuration": 11,
            },
        ],
    }

    with open(OUT_SCRIPT, "w", encoding="utf-8") as f:
        json.dump(storyboard, f, ensure_ascii=False, indent=2)

    print(f"✅ 分镜已生成: {OUT_SCRIPT}")
    print(f"   采集到真实推文 {len(tweets)} 条 | 精选热评 {len(comments)} 条入镜:")
    for c in comments:
        print(f"     ♥{c['likes']:<6} @{c['author']:<18} {c['content'][:48]}")


if __name__ == "__main__":
    main()
