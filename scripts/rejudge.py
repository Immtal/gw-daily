"""按当前规则/人工名单重判历史批次。

用于反馈闭环：你指出"这篇不该进""那篇漏了"之后，改 config/lexicon.json 或
config/overrides.json，再跑一次本脚本，所有历史批次会按新规则重新判定——
错的踢掉、漏的补回，不会把错判留在网站上。

用法：
    python scripts/rejudge.py            # 重判全部历史批次
    python scripts/rejudge.py --dry-run  # 只报告变化，不写文件
"""

from __future__ import annotations

import argparse
import sys

from build_site import build
from common import (
    ANNOUNCE_DIR, load_json, load_settings, log, setup_logging, utc_now_iso, write_json,
)
from fetch import fetch_metadata
from judge import Judge


def rejudge(dry_run: bool = False) -> int:
    settings = load_settings()
    judge = Judge(settings)
    paths = sorted(ANNOUNCE_DIR.glob("*.json"))
    if not paths:
        log.warning("没有历史批次")
        return 0

    total_added = total_removed = 0
    for path in paths:
        batch = load_json(path)
        if not batch:
            continue
        known = {p["id"]: p for p in batch.get("papers", [])}
        excluded_ids = [e["id"] for e in batch.get("excluded", []) if e.get("id") not in known]
        pool = list(known.values())
        if excluded_ids:
            pool += list(fetch_metadata(excluded_ids).values())

        included, excluded = judge.judge_all(pool)

        before = set(known)
        after = {p["id"] for p in included}
        added, removed = after - before, before - after
        total_added += len(added)
        total_removed += len(removed)

        log.info("%s：%d → %d 篇（新增 %d，移除 %d）",
                 batch["announcement_date"], len(before), len(after), len(added), len(removed))
        if added:
            log.info("  新增：%s", ", ".join(sorted(added)))
        if removed:
            log.info("  移除：%s", ", ".join(sorted(removed)))

        if dry_run:
            continue

        # 保留已翻译的中文摘要
        for paper in included:
            old = known.get(paper["id"], {})
            for key in ("abstract_zh", "translation_status", "translated_at"):
                if old.get(key) and not paper.get(key):
                    paper[key] = old[key]
            if not paper.get("abstract_zh"):
                paper.setdefault("translation_status", "pending")

        batch["papers"] = included
        batch["gw_count"] = len(included)
        batch["excluded"] = [
            {"id": p["id"], "title": p.get("title", ""), "score": p.get("gw_score", 0)}
            for p in excluded
        ]
        batch["rejudged_at"] = utc_now_iso()
        write_json(path, batch)

    print()
    print(f"重判完成：新增 {total_added} 篇，移除 {total_removed} 篇"
          + ("（dry-run，未写入）" if dry_run else ""))
    if not dry_run:
        build()
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    setup_logging()
    sys.exit(rejudge(dry_run=args.dry_run))
