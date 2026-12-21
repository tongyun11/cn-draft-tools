#!/usr/bin/env python3
"""Parse <!-- IMG: 类型 | 画面要求 | 参考链接 --> notes from a markdown article.

Usage: img_notes.py <article.md>
Prints JSON list in order of appearance: index, type, requirement, link, line.
"""
import json
import re
import sys

PAT = re.compile(r"<!--\s*IMG:\s*(.*?)\s*-->", re.S)


def parse(path):
    text = open(path, encoding="utf-8").read()
    notes = []
    for i, m in enumerate(PAT.finditer(text), 1):
        parts = [p.strip() for p in m.group(1).split("|")]
        notes.append({
            "index": i,
            "type": parts[0] if len(parts) > 0 else "",
            "requirement": parts[1] if len(parts) > 1 else "",
            "link": parts[2] if len(parts) > 2 else "",
            "line": text[: m.start()].count("\n") + 1,
        })
    return notes


if __name__ == "__main__":
    print(json.dumps(parse(sys.argv[1]), ensure_ascii=False, indent=2))
