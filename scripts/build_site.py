"""把 data/announcements/*.json 编译成静态站点（_site/）。

站点是纯静态的：一个 index.html + app.js + style.css + data/*.json。
部署时整个 _site/ 作为 GitHub Pages 的产物。
"""

from __future__ import annotations

import re
import shutil
from datetime import date, timedelta

from holidays import holiday_set
from common import (
    ANNOUNCE_DIR,
    SITE_OUT,
    SITE_SRC,
    load_json,
    load_settings,
    load_state,
    log,
    madrid_now,
    utc_now_iso,
    write_json,
)

ASSETS = ("index.html", "app.js", "style.css")

# arXiv 标题里常见的 LaTeX 包装，展示前去掉
_LATEX_WRAP = re.compile(
    r"\\(?:textit|textbf|emph|mathrm|textrm|textsf|mbox|text)\s*\{([^{}]*)\}"
)


def clean_title(text: str) -> str:
    prev = None
    out = text or ""
    while prev != out:
        prev = out
        out = _LATEX_WRAP.sub(r"\1", out)
    out = (out.replace("~", " ").replace("\\,", " ").replace("\\%", "%")
              .replace("\\ ", " "))
    return re.sub(r"\s+", " ", out).strip()


def _public_paper(p: dict) -> dict:
    return {
        "id": p["id"],
        "title": clean_title(p.get("title", "")),
        "authors": p.get("authors", []),
        "categories": p.get("categories", []),
        "primary_category": p.get("primary_category", ""),
        "abstract": p.get("abstract", ""),
        "abstract_zh": p.get("abstract_zh"),
        "translation_status": p.get("translation_status", "pending"),
        "gw_confidence": p.get("gw_confidence", "medium"),
        "gw_score": p.get("gw_score", 0),
        "gw_evidence": p.get("gw_evidence", []),
        "judge_mode": p.get("judge_mode", "rule"),
        "judge_note": p.get("judge_note"),
        "submitted": p.get("submitted", ""),
        "version": p.get("version", "1"),
        "abs_url": p.get("abs_url", f"https://arxiv.org/abs/{p['id']}"),
        "pdf_url": p.get("pdf_url", f"https://arxiv.org/pdf/{p['id']}"),
    }


def load_batches() -> list[dict]:
    batches = []
    for path in sorted(ANNOUNCE_DIR.glob("*.json")):
        data = load_json(path)
        if not data or "announcement_date" not in data:
            continue
        batches.append(data)
    batches.sort(key=lambda b: b["announcement_date"], reverse=True)
    return batches


def find_gaps(dates: list[str], state: dict) -> list[str]:
    """找出"本该有、却没有"的公告日。

    只检查最近一次归档之后的日期——归档开始之前的空白属于历史，不该报成缺口；
    今天也不算（公告可能还没发布），所以只看到昨天为止。
    """
    parsed = sorted({date.fromisoformat(d) for d in dates if d}, reverse=True)
    if not parsed:
        return []
    today = madrid_now().date()
    latest = parsed[0]
    gaps: list[str] = []
    cur = latest + timedelta(days=1)
    while cur < today:
        if cur.weekday() < 5:
            gaps.append(cur.isoformat())
        cur += timedelta(days=1)
    for d in state.get("failed_dates", []) or []:
        if d not in dates:
            gaps.append(d)
    return sorted({g for g in gaps
                   if (today - date.fromisoformat(g)).days <= 14}, reverse=True)


def build() -> dict:
    settings = load_settings()
    site_cfg = settings.get("site", {})
    state = load_state()
    batches = load_batches()
    limit = int(site_cfg.get("max_batches_in_index", 120))

    SITE_OUT.mkdir(parents=True, exist_ok=True)
    data_dir = SITE_OUT / "data"
    if data_dir.exists():
        shutil.rmtree(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    for name in ASSETS:
        src = SITE_SRC / name
        if src.exists():
            shutil.copy2(src, SITE_OUT / name)
    (SITE_OUT / ".nojekyll").write_text("", encoding="utf-8")

    index_entries = []
    pending_total = 0
    for batch in batches[:limit]:
        papers = [_public_paper(p) for p in batch.get("papers", [])]
        pending = sum(1 for p in papers if p["translation_status"] != "ok")
        pending_total += pending
        write_json(data_dir / f"batch-{batch['announcement_date']}.json", {
            "date": batch["announcement_date"],
            "source": batch.get("source", ""),
            "total_new": batch.get("total_new", 0),
            "gw_count": len(papers),
            "pending": pending,
            "papers": papers,
        })
        index_entries.append({
            "date": batch["announcement_date"],
            "gw_count": len(papers),
            "total_new": batch.get("total_new", 0),
            "pending": pending,
        })

    dates = [b["announcement_date"] for b in batches]
    gaps = find_gaps(dates, state)

    # 工作日却没有当天公告 → 节假日/顺延提示（周末不提示）
    notice = None
    if index_entries:
        latest = date.fromisoformat(index_entries[0]["date"])
        today = madrid_now().date()
        day_gap = (today - latest).days
        if today.isoformat() in holiday_set():
            notice = {
                "date": today.isoformat(),
                "text": (f"今天是 arXiv 假日，官方不发布新公告。"
                         f"最近一次公告为 {latest.isoformat()}。"),
            }
        elif today.weekday() < 5 and 1 <= day_gap <= 4:
            notice = {
                "date": today.isoformat(),
                "text": (f"arXiv 今日暂无新公告（公告顺延或尚未发布），"
                         f"最近一次公告为 {latest.isoformat()}。"),
            }

    index = {
        "generated_at": utc_now_iso(),
        "title": site_cfg.get("title", "引力波每日公告"),
        "subtitle": site_cfg.get("subtitle", ""),
        "latest": index_entries[0]["date"] if index_entries else None,
        "latest_gw_count": index_entries[0]["gw_count"] if index_entries else 0,
        "latest_total_new": index_entries[0]["total_new"] if index_entries else 0,
        "batches": index_entries,
        "pending_total": pending_total,
        "gaps": gaps,
        "notice": notice,
        "categories": settings.get("categories", []),
    }
    write_json(data_dir / "index.json", index)
    log.info("站点已生成：%d 个公告批次，最新 %s（%d 篇引力波相关）",
             len(index_entries), index["latest"], index["latest_gw_count"] or 0)
    return index


if __name__ == "__main__":
    from common import setup_logging

    setup_logging()
    build()
