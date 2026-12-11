#!/usr/bin/env python3
"""
Facebook 竞对同步
-----------------
和 sync_content.py(Instagram)用同一套筛选规则、写进同一个 `posts` 表,
tracker = 'FB'。竞对名单也在同一个 `competitors` 表:tracker 填 FB,
username 填专页链接或专页账号名(只支持公开专页,不支持个人账号)。

Env (required): APIFY_TOKEN, SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY
Env (optional): FB_RESULTS_LIMIT (15) 每个专页抓多少条(越多 Apify 越贵)
"""

import os
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone

import sync_content as sc

sc.TRACKER = "FB"
FB_RESULTS_LIMIT = sc._envi("FB_RESULTS_LIMIT", 15)


def fb_handle(value):
    """'https://www.facebook.com/MyPage/' -> 'mypage'. Numeric id for
    profile.php?id=123 links. Empty string when it is not a page link."""
    v = (value or "").strip()
    if "facebook.com" in v:
        u = urllib.parse.urlparse(v if "://" in v else "https://" + v)
        parts = [p for p in u.path.split("/") if p]
        if not parts:
            return ""
        if parts[0] == "profile.php":
            return (urllib.parse.parse_qs(u.query).get("id") or [""])[0]
        if parts[0] in ("pages", "people", "p"):
            v = parts[-1]
        elif parts[0] in ("share", "groups", "watch", "reel"):
            return ""
        else:
            v = parts[0]
    return v.lstrip("@").strip().lower()


def fb_url(handle):
    if handle.isdigit():
        return f"https://www.facebook.com/profile.php?id={handle}"
    return f"https://www.facebook.com/{handle}"


def match_handle(item, wanted, keys):
    """Which of our pages does this scraped item belong to?"""
    for k in keys:
        h = fb_handle(str(item.get(k) or ""))
        if h in wanted:
            return h
    return ""


def main():
    token = (os.environ.get("APIFY_TOKEN") or "").strip()
    if not token or not sc.SUPABASE_URL or not os.environ.get("SUPABASE_SERVICE_ROLE_KEY"):
        print("ERROR: APIFY_TOKEN / SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY required")
        sys.exit(1)

    rows = sc.sb("competitors?select=username&tracker=eq.FB&active=is.true")
    names = sorted({h for h in (fb_handle(r.get("username")) for r in rows) if h})
    if not names:
        print("No active FB competitors in Supabase — nothing to do.")
        return
    print(f"[FB] {len(names)} pages: {', '.join(names)}")
    wanted = set(names)
    start_urls = [{"url": fb_url(n)} for n in names]

    pages = sc.run_actor(token, "apify~facebook-pages-scraper",
                         {"startUrls": start_urls}, "Step 1 pages")
    followers = {}
    for pg in pages:
        h = match_handle(pg, wanted, ("facebookUrl", "pageUrl", "pageName", "pageId"))
        count = pg.get("followers") or pg.get("likes") or 0
        if h and count:
            followers[h] = int(count)
    print(f"  followers for {len(followers)}/{len(names)}")

    posts = sc.run_actor(token, "apify~facebook-posts-scraper",
                         {"startUrls": start_urls, "resultsLimit": FB_RESULTS_LIMIT},
                         "Step 2 posts")
    print(f"  scraped {len(posts)} posts (<= {FB_RESULTS_LIMIT}/page)")

    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=sc.DAYS_BACK)).date().isoformat()

    # reshape into the Instagram field names, so sc.to_rows applies the same rules
    shaped, links = [], {}
    for p in posts:
        h = match_handle(p, wanted, ("inputUrl", "facebookUrl", "pageName"))
        pid = str(p.get("postId") or "").strip()
        url = p.get("url") or p.get("topLevelUrl") or ""
        date = sc.parse_date(p.get("time") or p.get("timestamp"))
        if not h or not pid.isalnum() or not url or (date and date < cutoff):
            continue
        media = [m for m in (p.get("media") or []) if isinstance(m, dict)]
        is_video = ("/reel/" in url or "/videos/" in url or bool(p.get("viewsCount"))
                    or any(m.get("__typename") == "Video" for m in media))
        text = p.get("text") or ""
        post_id = "fb_" + pid
        links[post_id] = url
        shaped.append({
            "shortCode": post_id,
            "ownerUsername": h,
            "likesCount": p.get("likes") or 0,
            "commentsCount": p.get("comments") or 0,
            "type": "Video" if is_video else "Image",
            "isVideo": is_video,
            "caption": text,
            "hashtags": [w.lstrip("#") for w in text.split() if w.startswith("#")],
            "timestamp": p.get("time") or p.get("timestamp"),
            "displayUrl": next((m.get("thumbnail") for m in media if m.get("thumbnail")), None),
        })

    today = now.date().isoformat()
    out = sc.to_rows(shaped, followers, today)
    for r in out:
        r["post_url"] = links[r["post_id"]]

    if out:
        for i in range(0, len(out), 100):
            sc.sb("posts?on_conflict=post_id", method="POST", data=out[i:i+100],
                  prefer="resolution=merge-duplicates,return=minimal")
        print(f"[Upsert] {len(out)} Facebook rows written")
    else:
        print("[Upsert] no Facebook posts kept — check the page links in the "
              "competitors table")

    print("Done.")


if __name__ == "__main__":
    main()
