#!/usr/bin/env python3
"""Search Wikimedia Commons for real images via the official API.

Usage:
  wikimedia.py search "<query>" [--limit 8]
  wikimedia.py download <file_page_url_or_title> <out_path>

Search prints JSON: title, page_url (source page to record), image_url,
width, height, mime, license. Only raster images (jpeg/png) are returned.
Download fetches the original file; record the page_url as the source.
"""
import argparse
import json
import sys
import urllib.parse
import urllib.request

API = "https://commons.wikimedia.org/w/api.php"
UA = {"User-Agent": "md-publish/1.0 (personal editorial workflow)"}


def api_get(params):
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def search(query, limit):
    data = api_get({
        "action": "query", "format": "json",
        "generator": "search", "gsrsearch": f"filetype:bitmap {query}",
        "gsrnamespace": 6, "gsrlimit": limit,
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": 1600,
    })
    pages = (data.get("query") or {}).get("pages") or {}
    out = []
    for page in sorted(pages.values(), key=lambda p: p.get("index", 999)):
        info = (page.get("imageinfo") or [{}])[0]
        if info.get("mime") not in ("image/jpeg", "image/png"):
            continue
        meta = info.get("extmetadata") or {}
        out.append({
            "title": page.get("title"),
            "page_url": info.get("descriptionurl"),
            "image_url": info.get("url"),
            "thumb_url": info.get("thumburl"),
            "width": info.get("width"), "height": info.get("height"),
            "mime": info.get("mime"),
            "license": (meta.get("LicenseShortName") or {}).get("value"),
        })
    return out


def download(title_or_url, out_path):
    title = title_or_url
    if title.startswith("http"):
        title = urllib.parse.unquote(title.rstrip("/").rsplit("/", 1)[-1])
    if not title.startswith("File:"):
        title = "File:" + title
    data = api_get({
        "action": "query", "format": "json", "titles": title,
        "prop": "imageinfo", "iiprop": "url|size|mime",
    })
    pages = (data.get("query") or {}).get("pages") or {}
    for page in pages.values():
        info = (page.get("imageinfo") or [{}])[0]
        if info.get("url"):
            req = urllib.request.Request(info["url"], headers=UA)
            with urllib.request.urlopen(req, timeout=60) as r, open(out_path, "wb") as f:
                f.write(r.read())
            return {"saved": out_path, "source_page": info.get("descriptionurl"),
                    "image_url": info["url"], "width": info.get("width"),
                    "height": info.get("height")}
    raise SystemExit(f"not found on Commons: {title}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search"); s.add_argument("query"); s.add_argument("--limit", type=int, default=8)
    d = sub.add_parser("download"); d.add_argument("title"); d.add_argument("out")
    args = ap.parse_args()
    result = search(args.query, args.limit) if args.cmd == "search" else download(args.title, args.out)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
