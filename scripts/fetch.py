"""抓取 arXiv 公告批次。

主路径：读每个分类的 /list/<cat>/new 页面——页面上的
"Showing new listings for <日期>" 就是 arXiv 自己标注的公告日期，
它对应的是「最新一次公告」，不涉及提交时间。

备路径：OAI-PMH 按 datestamp 补抓历史某一天的公告（用于某天运行失败后的补救）。
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable

from common import (
    http_get,
    load_settings,
    log,
    parse_announcement_label,
    parse_iso_date,
    polite_sleep,
    utc_now_iso,
)

ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV_NS = "{http://arxiv.org/schemas/atom}"

LIST_URL = "https://arxiv.org/list/{cat}/new?show=2000&_={ts}"
API_URL = "https://export.arxiv.org/api/query"
OAI_URL = "https://oaipmh.arxiv.org/oai"

ABS_LINK = re.compile(r'href\s*=\s*"/abs/(\d{4}\.\d{4,5})')
H3_SPLIT = re.compile(r"<h3[^>]*>", re.I)
TAG = re.compile(r"<[^>]+>")
WS = re.compile(r"\s+")


@dataclass
class Listing:
    """单个分类公告页面解析结果。"""

    category: str
    announcement_date: date | None = None
    new: list[str] = field(default_factory=list)
    cross: list[str] = field(default_factory=list)
    replacements: list[str] = field(default_factory=list)
    counts: dict = field(default_factory=dict)


def _text(fragment: str) -> str:
    return WS.sub(" ", TAG.sub(" ", fragment)).strip()


def parse_listing(html: str, category: str) -> Listing:
    """解析 /new 页面：识别公告日期，并按「新投稿 / 交叉列表 / 替换」分段取 ID。"""
    listing = Listing(category=category)

    m = re.search(r"Showing new listings for\s*(.{0,200}?)</h3>", html, re.S | re.I)
    if m:
        listing.announcement_date = parse_announcement_label(_text(m.group(1)))
    if listing.announcement_date is None:
        m = re.search(r"Showing new listings for\s*(.{0,120})", html, re.S | re.I)
        if m:
            listing.announcement_date = parse_announcement_label(_text(m.group(1))[:80])

    segments = H3_SPLIT.split(html)
    kind: str | None = None
    for seg in segments[1:]:
        header = _text(seg[:160]).lower()
        if header.startswith("new submissions"):
            kind = "new"
        elif header.startswith("cross submissions") or header.startswith("cross lists"):
            kind = "cross"
        elif header.startswith("replacement submissions"):
            kind = "replacements"
        else:
            # 其它标题（日期、导航等）不改变当前分段，但也不取 ID
            if "submission" in header or "cross" in header:
                kind = None
            continue
        ids = [i for i in ABS_LINK.findall(seg)]
        # 去重且保持顺序
        seen: set[str] = set()
        uniq = [i for i in ids if not (i in seen or seen.add(i))]
        getattr(listing, kind).extend(uniq)
        cm = re.search(r"showing\s+(\d+)\s+of\s+(\d+)", header)
        if cm:
            listing.counts[kind] = (int(cm.group(1)), int(cm.group(2)))

    for attr in ("new", "cross", "replacements"):
        seen = set()
        setattr(listing, attr, [i for i in getattr(listing, attr)
                                if not (i in seen or seen.add(i))])
    return listing


def fetch_category_listing(category: str) -> Listing:
    url = LIST_URL.format(cat=category, ts=int(time.time()))
    resp = http_get(url, timeout=90)
    listing = parse_listing(resp.text, category)
    shown = ", ".join(f"{k}={v[0]}/{v[1]}" for k, v in listing.counts.items())
    log.info("  %-16s 公告日期=%s  %s", category, listing.announcement_date, shown)
    if listing.announcement_date is None:
        raise RuntimeError(f"{category}: 未能从公告页解析出公告日期（页面结构可能变了）")
    for key, (shown_n, total) in listing.counts.items():
        if shown_n < total:
            log.warning("  %s: %s 只显示了 %d/%d 条，可能有截断", category, key, shown_n, total)
    return listing


@dataclass
class Announcement:
    """一次公告的合并结果（跨所有分类）。"""

    date: date
    ids: list[str]
    categories: dict[str, list[str]]
    total_new: int
    replacements: list[str]
    per_category_date: dict[str, str]
    source: str = "/list/*/new"

    def to_json(self) -> dict:
        return {
            "announcement_date": self.date.isoformat(),
            "source": self.source,
            "fetched_at": utc_now_iso(),
            "total_new": self.total_new,
            "categories": self.categories,
            "per_category_date": self.per_category_date,
            "ids": self.ids,
            "replacements": self.replacements,
        }


def fetch_announcement(only: Iterable[str] | None = None) -> Announcement:
    """逐分类读 /new，合并成一次公告。"""
    settings = load_settings()
    cats = list(only) if only else list(settings["categories"])
    log.info("抓取公告页：%d 个分类", len(cats))

    listings: list[Listing] = []
    for idx, cat in enumerate(cats):
        if idx:
            polite_sleep()
        try:
            listings.append(fetch_category_listing(cat))
        except Exception as exc:  # 单个分类失败不应中断整批
            log.error("  %s 抓取失败：%s", cat, exc)

    if not listings:
        raise RuntimeError("所有分类都抓取失败")

    dates = Counter(l.announcement_date for l in listings)
    announce_date = dates.most_common(1)[0][0]
    if len(dates) > 1:
        log.warning("各分类公告日期不一致：%s，取最新的 %s",
                    {str(k): v for k, v in dates.items()}, announce_date)

    def ordered(pick) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for l in listings:
            for i in pick(l):
                if i not in seen:
                    seen.add(i)
                    out.append(i)
        return out

    ids = ordered(lambda l: l.new + l.cross)
    replacements = ordered(lambda l: l.replacements)
    cats_for: dict[str, list[str]] = {}
    for l in listings:
        for i in l.new + l.cross:
            cats_for.setdefault(i, [])
            if l.category not in cats_for[i]:
                cats_for[i].append(l.category)

    result = Announcement(
        date=announce_date,
        ids=ids,
        categories=cats_for,
        total_new=len(ids),
        replacements=replacements,
        per_category_date={l.category: str(l.announcement_date) for l in listings},
    )
    log.info("合并完成：公告日期 %s，新论文 %d 篇（含交叉列表），替换版 %d 篇",
             announce_date, len(ids), len(replacements))
    return result


# --------------------------------------------------------------------------- #
# 元数据（API）
# --------------------------------------------------------------------------- #
def _parse_atom(xml_text: str) -> list[dict]:
    papers: list[dict] = []
    root = ET.fromstring(xml_text)
    for entry in root.findall(f"{ATOM}entry"):
        raw_id = (entry.findtext(f"{ATOM}id") or "").strip()
        m = re.search(r"abs/(\d{4}\.\d{4,5})", raw_id)
        if not m:
            continue
        arxiv_id = m.group(1)
        categories = [c.get("term") for c in entry.findall(f"{ATOM}category") if c.get("term")]
        primary = entry.find(f"{ARXIV_NS}primary_category")
        pdf = ""
        for link in entry.findall(f"{ATOM}link"):
            if link.get("title") == "pdf" or link.get("type") == "application/pdf":
                pdf = link.get("href", "")
        papers.append({
            "id": arxiv_id,
            "title": WS.sub(" ", entry.findtext(f"{ATOM}title") or "").strip(),
            "abstract": WS.sub(" ", entry.findtext(f"{ATOM}summary") or "").strip(),
            "authors": [WS.sub(" ", a.findtext(f"{ATOM}name") or "").strip()
                        for a in entry.findall(f"{ATOM}author")],
            "categories": categories,
            "primary_category": (primary.get("term") if primary is not None else
                                 (categories[0] if categories else "")),
            "comment": WS.sub(" ", entry.findtext(f"{ARXIV_NS}comment") or "").strip(),
            "submitted": (entry.findtext(f"{ATOM}published") or "").strip(),
            "version": (re.search(r"v(\d+)$", raw_id).group(1) if re.search(r"v(\d+)$", raw_id) else "1"),
            "pdf_url": pdf or f"https://arxiv.org/pdf/{arxiv_id}",
            "abs_url": f"https://arxiv.org/abs/{arxiv_id}",
        })
    return papers


def fetch_metadata(ids: list[str]) -> dict[str, dict]:
    """按 ID 批量取标题/摘要/作者/分类。"""
    settings = load_settings()
    out: dict[str, dict] = {}
    chunks = [ids[i:i + 100] for i in range(0, len(ids), 100)]
    log.info("拉取元数据：%d 篇，分 %d 次请求", len(ids), len(chunks))
    for n, chunk in enumerate(chunks):
        if n:
            polite_sleep()
        params = {"id_list": ",".join(chunk), "max_results": str(len(chunk))}
        try:
            resp = http_get(API_URL, params=params, timeout=120)
            for p in _parse_atom(resp.text):
                out[p["id"]] = p
        except Exception as exc:
            log.error("元数据请求失败（%d 篇）：%s", len(chunk), exc)
        log.info("  已获取 %d/%d", len(out), len(ids))
    # 补漏：限流时整块失败会导致"论文凭空消失"，这里对缺失的 ID 再单独试两轮
    for attempt in (1, 2):
        missing = [i for i in ids if i not in out]
        if not missing:
            break
        log.warning("元数据缺失 %d 篇，单独重试第 %d 轮", len(missing), attempt)
        polite_sleep()
        for chunk in [missing[i:i + 20] for i in range(0, len(missing), 20)]:
            try:
                resp = http_get(API_URL, params={"id_list": ",".join(chunk),
                                                 "max_results": str(len(chunk))}, timeout=120)
                for p in _parse_atom(resp.text):
                    out[p["id"]] = p
            except Exception as exc:
                log.warning("  重试仍失败（%d 篇）：%s", len(chunk), exc)
            time.sleep(1.0)

    missing = [i for i in ids if i not in out]
    if missing:
        ratio = len(missing) / max(1, len(ids))
        log.error("仍有 %d/%d 篇（%.0f%%）取不到元数据：%s",
                  len(missing), len(ids), ratio * 100, ", ".join(missing[:8]))
        # 缺失过多时不写批次，让任务失败并由上层重试，避免"当天悄悄少一堆论文"
        if len(missing) > max(3, int(len(ids) * 0.02)):
            raise RuntimeError(f"元数据缺失 {len(missing)}/{len(ids)} 篇，疑似 arXiv 限流，本次不写入")
    return out


# --------------------------------------------------------------------------- #
# 补抓（OAI-PMH，按公告日期）
# --------------------------------------------------------------------------- #
def fetch_oai_ids(day: date, categories: Iterable[str]) -> list[str]:
    """按 datestamp 取某一天公告涉及的 ID（含替换版，由调用方去重）。"""
    ids: list[str] = []
    seen: set[str] = set()
    for cat in categories:
        params = {
            "verb": "ListRecords",
            "metadataPrefix": "arXiv",
            "set": f"physics:{cat}",
            "from": day.isoformat(),
            "until": day.isoformat(),
        }
        token: str | None = None
        for _ in range(20):
            p = dict(params)
            if token:
                p = {"verb": "ListRecords", "resumptionToken": token}
            try:
                resp = http_get(OAI_URL, params=p, timeout=120)
            except Exception as exc:
                log.error("OAI 补抓失败 %s %s：%s", cat, day, exc)
                break
            text = resp.text
            for m in re.finditer(r"<identifier>oai:arXiv\.org:(\d{4}\.\d{4,5})", text):
                if m.group(1) not in seen:
                    seen.add(m.group(1))
                    ids.append(m.group(1))
            tm = re.search(r"<resumptionToken[^>]*>([^<]+)</resumptionToken>", text)
            token = tm.group(1).strip() if tm else None
            if not token:
                break
            polite_sleep()
        polite_sleep()
    log.info("OAI 补抓 %s：%d 篇", day, len(ids))
    return ids


def latest_archived(state: dict) -> date | None:
    dates = [parse_iso_date(d) for d in state.get("archived", [])]
    dates = [d for d in dates if d]
    return max(dates) if dates else None


def peek_announcement_date() -> date | None:
    """只读一个分类的公告页，快速判断"最新一次公告是哪天"。

    用于让每天多次的空转运行只发一个请求就退出。
    """
    try:
        resp = http_get(LIST_URL.format(cat="gr-qc", ts=int(time.time())), timeout=60)
        return parse_listing(resp.text, "gr-qc").announcement_date
    except Exception as exc:
        log.warning("探测公告日期失败：%s", exc)
        return None
