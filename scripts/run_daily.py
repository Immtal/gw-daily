"""每日主流程。

1) 时间守卫（马德里时间早上、周一到周五；手动触发时跳过）
2) 读 arXiv 各分类 /new 页面 → 得到「最新一次公告」的日期与论文 ID
3) 若该公告已入库 → 只补译 + 重建站点，然后结束
4) 取元数据 → 引力波判定 → 翻译摘要 → 落盘 → 重建站点
"""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from datetime import date, timedelta

from build_site import build
from common import (
    ANNOUNCE_DIR,
    load_json,
    load_settings,
    load_state,
    log,
    madrid_now,
    save_state,
    setup_logging,
    utc_now_iso,
    write_json,
)
from fetch import (Announcement, fetch_announcement, fetch_metadata, fetch_oai_ids,
                   peek_announcement_date)
from holidays import is_holiday
from judge import Judge
from llm import LLMClient


def should_run(force: bool) -> tuple[bool, str]:
    """是否需要执行。

    GitHub 的定时任务可能延迟几小时（实测有一次晚了 7 小时），所以这里不再限制
    "必须在早上 8-11 点"——是否真的抓取，由"这一次公告是否已经入库"决定，
    重复运行只会重建站点，不会重复发布。
    """
    if force or os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        return True, "手动触发"
    now = madrid_now()
    return True, f"定时/推送触发（马德里 {now:%Y-%m-%d %H:%M}）"


def collect_pending_translations() -> list[dict]:
    """所有历史批次里还没有中文摘要的论文，用于补译。"""
    pending: list[dict] = []
    for path in sorted(ANNOUNCE_DIR.glob("*.json")):
        data = load_json(path)
        if not data:
            continue
        for p in data.get("papers", []):
            if p.get("translation_status") != "ok" or not p.get("abstract_zh"):
                pending.append(p)
    return pending


def persist_translations(papers: list[dict]) -> None:
    """把补译结果按 ID 写回各自批次文件。"""
    fresh = {p["id"]: p for p in papers if p.get("abstract_zh")}
    if not fresh:
        return
    for path in sorted(ANNOUNCE_DIR.glob("*.json")):
        data = load_json(path)
        if not data:
            continue
        changed = False
        for paper in data.get("papers", []):
            src = fresh.get(paper.get("id"))
            if src and not paper.get("abstract_zh"):
                paper["abstract_zh"] = src["abstract_zh"]
                paper["translation_status"] = src.get("translation_status", "ok")
                paper["translated_at"] = src.get("translated_at")
                changed = True
        if changed:
            write_json(path, data)


def wait_for_new_announcement(deadline_min: int = 95) -> None:
    """早上运行时，如果最新公告还是上一批，就原地等它刷新。

    arXiv 的列表页走 CDN，新批次出现的时刻不固定（实测在 06:00–09:00 之间浮动），
    与其让任务秒退、等第二天，不如在运行里等——数据一出现就立刻处理。
    """
    import time as _t
    now = madrid_now()
    # 只在早上等；今天的批次已经在库里的，也无需等
    if not (5 <= now.hour <= 9):
        return
    have = archived_dates()
    if have and max(date.fromisoformat(d) for d in have) >= now.date():
        return
    # 退避轮询：5、10、15、20、20、20 分钟，一共只发 6 次请求
    schedule = [300, 600, 900, 1200, 1200, 1200]
    waited = 0
    for step in schedule:
        peek = peek_announcement_date()
        if peek and peek.isoformat() not in archived_dates():
            if waited:
                log.info("等待 %d 分钟后，新公告 %s 已出现", waited // 60, peek)
            return
        log.info("最新公告仍是 %s，%d 分钟后再查（已等待 %d 分钟）",
                 peek, step // 60, waited // 60)
        _t.sleep(step)
        waited += step
        if waited >= deadline_min * 60:
            break
    log.warning("等待 %d 分钟仍未见新公告，本轮结束", deadline_min)


def archived_dates() -> set[str]:
    """已归档的公告日期 = state 记录 ∪ 磁盘上的批次文件。"""
    state = load_state()
    return set(state.get("archived", [])) | {p.stem for p in ANNOUNCE_DIR.glob("*.json")}


def heal_missing_days(no_translate: bool) -> int:
    """补抓"最近几天该有却没有"的公告批次。

    只补最近一次归档之后的日期，不会把历史里被人工删掉的批次复活。
    """
    have = archived_dates()
    parsed = sorted(date.fromisoformat(d) for d in have if d)
    if not parsed:
        return 0
    floor, today = parsed[0], madrid_now().date()
    start = max(floor + timedelta(days=1), today - timedelta(days=8))
    healed = 0
    cur = start
    while cur < today:
        iso = cur.isoformat()
        if cur.weekday() < 5 and iso not in have:
            log.warning("检测到缺口：%s 没有批次，自动补抓", iso)
            run(force=True, no_translate=no_translate, backfill_date=iso, heal=False)
            healed += 1
        cur += timedelta(days=1)
    return healed


def run(force: bool = False, no_translate: bool = False,
        backfill_date: str | None = None, heal: bool = True) -> int:
    settings = load_settings()
    state = load_state()

    ok, why = should_run(force)
    if not ok:
        log.info("跳过本次运行：%s", why)
        return 0
    log.info("开始运行：%s", why)

    # 不做"第二天补缺"：每天的结果必须在当天早上拿到，失败就在当天的下一个时段重试

    # arXiv 假日：当天不公告，直接结束，不做任何轮询
    if not backfill_date and is_holiday(madrid_now().date()):
        log.info("今天是 arXiv 假日（官方休假日历），今天不会有新公告")
        build()
        return 0

    # 定时/外部触发的早间运行：公告还没刷新就原地等，而不是秒退等明天
    if (not backfill_date and not force
            and os.environ.get("GITHUB_EVENT_NAME") in ("schedule", "workflow_dispatch")):
        wait_for_new_announcement()

    # 手动触发时勾了 "refresh" 才强制重抓；外部定时器的 dispatch 不带这个参数，
    # 已归档就快速退出（约 1 秒），不会反复消耗抓取和翻译
    refresh = (os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
               and str(os.environ.get("INPUT_REFRESH", "")).lower() in {"1", "true", "yes"})

    if backfill_date:
        day = date.fromisoformat(backfill_date)
        ids = fetch_oai_ids(day, settings.get("categories", []))
        if not ids:
            log.error("补抓 %s 没有得到任何记录", backfill_date)
            return 1
        announcement = Announcement(date=day, ids=ids, categories={},
                                    total_new=len(ids), replacements=[],
                                    per_category_date={}, source="OAI 补抓")
    else:
        # 轻量预检：只读一个分类就能知道最新公告是哪天，避免 9 个定时任务
        # 每次都把 10 个分类全抓一遍
        peek = peek_announcement_date()
        if peek and peek.isoformat() in archived_dates() and not refresh:
            log.info("最新公告 %s 已入库，本轮只补译与重建", peek)
            if not no_translate:
                pending = collect_pending_translations()
                if pending:
                    stats = LLMClient(settings).translate_many(pending)
                    if stats["ok"]:
                        persist_translations(pending)
            state["last_run"] = utc_now_iso()
            save_state(state)
            build()
            return 0
        announcement = fetch_announcement()
    ann_date = announcement.date.isoformat()
    # 以磁盘上的批次文件为准做一次对齐，避免 state 丢字段导致重复处理
    archived = set(state.get("archived", [])) | {p.stem for p in ANNOUNCE_DIR.glob("*.json")}

    if ann_date in archived and not refresh:
        log.info("arXiv 最新公告 %s 已在库中（尚未有更新的一次公告），本轮只做补译与重建", ann_date)
        if not no_translate:
            pending = collect_pending_translations()
            if pending:
                stats = LLMClient(settings).translate_many(pending)
                if stats["ok"]:
                    persist_translations(pending)
                if stats.get("fatal"):
                    log.error("翻译接口不可用：%s", stats["fatal"])
        state["last_run"] = utc_now_iso()
        save_state(state)
        build()
        return 0

    papers_meta = fetch_metadata(announcement.ids)
    papers = []
    for pid in announcement.ids:
        meta = papers_meta.get(pid)
        if not meta:
            continue
        # 补抓走的是 OAI 的"当天被修改"记录，含已发表论文的 v2/v3 更新，
        # 只保留首版（v1），避免把旧论文的替换版当成新论文。
        if backfill_date and str(meta.get("version", "1")) != "1":
            continue
        meta["announcement_date"] = ann_date
        meta["listing_categories"] = announcement.categories.get(pid, [])
        papers.append(meta)

    included, excluded = Judge(settings).judge_all(papers)

    if not no_translate:
        client = LLMClient(settings)
        # 先把历史批次里欠下的中文补上，再翻今天这批，避免 key 挂过一天后旧文章永远待补译
        current_ids = {p["id"] for p in included}
        backlog = [p for p in collect_pending_translations() if p.get("id") not in current_ids]
        if backlog:
            log.info("补译历史待补译 %d 篇", len(backlog))
            back_stats = client.translate_many(backlog, limit=min(30, client.max_per_run))
            if back_stats["ok"]:
                persist_translations(backlog)
        stats = client.translate_many(included)
        if stats.get("fatal"):
            log.error("翻译接口不可用（%s），本轮中文摘要标记为待补译", stats["fatal"])
    else:
        for p in included:
            p.setdefault("translation_status", "pending")

    # 重跑同一批时，保留已经翻好的中文摘要
    previous = load_json(ANNOUNCE_DIR / f"{ann_date}.json") or {}
    old_map = {p["id"]: p for p in previous.get("papers", [])}
    for paper in included:
        old = old_map.get(paper["id"])
        if old and old.get("abstract_zh") and not paper.get("abstract_zh"):
            paper["abstract_zh"] = old["abstract_zh"]
            paper["translation_status"] = old.get("translation_status", "ok")
            paper["translated_at"] = old.get("translated_at")

    batch = {
        "announcement_date": ann_date,
        "fetched_at": utc_now_iso(),
        "source": announcement.source,
        "total_new": announcement.total_new,
        "categories_scanned": sorted(announcement.per_category_date.keys()),
        "per_category_date": announcement.per_category_date,
        "replacements_count": len(announcement.replacements),
        "gw_count": len(included),
        "papers": included,
        "excluded": [
            {"id": p["id"], "title": p.get("title", ""), "score": p.get("gw_score", 0)}
            for p in excluded
        ],
    }
    write_json(ANNOUNCE_DIR / f"{ann_date}.json", batch)

    archived.add(ann_date)
    state["archived"] = sorted(archived)
    state["last_run"] = utc_now_iso()
    state["failed_dates"] = [d for d in state.get("failed_dates", []) if d != ann_date]
    save_state(state)

    index = build()
    pending = index.get("pending_total", 0)
    print()
    print("=" * 58)
    print(f"公告日期      {ann_date}")
    scope = (f"{len(announcement.per_category_date)} 个分类"
             if announcement.per_category_date else "OAI 补抓")
    print(f"该批新论文    {len(papers)} 篇（{scope}）")
    print(f"引力波相关    {len(included)} 篇")
    print(f"中文摘要      {sum(1 for p in included if p.get('translation_status') == 'ok')} 篇已译"
          + (f"，{pending} 篇待补译" if pending else ""))
    print(f"站点输出      _site/（最新批次 {index.get('latest')}）")
    print("=" * 58)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="arXiv 引力波每日公告")
    parser.add_argument("--force", action="store_true", help="忽略时间窗口限制")
    parser.add_argument("--no-translate", action="store_true", help="跳过翻译（调试用）")
    parser.add_argument("--rebuild-only", action="store_true", help="只重建站点")
    parser.add_argument("--backfill", metavar="YYYY-MM-DD",
                        help="按公告日期补抓某一天（用于某次运行失败后补救）")
    args = parser.parse_args()

    setup_logging(verbose=bool(os.environ.get("GW_DEBUG")))
    try:
        if args.rebuild_only:
            build()
            return 0
        return run(force=args.force or bool(args.backfill),
                   no_translate=args.no_translate, backfill_date=args.backfill)
    except Exception:
        traceback.print_exc()
        try:
            state = load_state()
            failed = state.setdefault("failed_dates", [])
            today = date.today().isoformat()
            if today not in failed:
                failed.append(today)
            state["last_error"] = traceback.format_exc(limit=3)
            save_state(state)
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
