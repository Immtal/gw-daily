"""引力波相关性判定。

思路：arXiv 的分类标签只是召回入口，真正决定"这篇是不是引力波工作"的是
标题与摘要里的实质内容。这里用加权词典打分（标题权重 ×3），并对
"同名异义"（大气/海洋的 gravity wave、地震波、Alfvén 波等）做硬性否决。

判定依据（命中了哪些词、得分多少）会写进数据文件，便于人工核对与事后重判。
"""

from __future__ import annotations

import re
from typing import Iterable

from common import load_lexicon, load_overrides, log, normalize_text


class Judge:
    def __init__(self, settings: dict | None = None):
        settings = settings or {}
        judge_cfg = settings.get("judge", {}) if settings else {}
        self.threshold = float(judge_cfg.get("threshold", 6.0))
        self.high_threshold = float(judge_cfg.get("high_confidence_threshold", 14.0))
        self.llm_adjudicate = bool(judge_cfg.get("llm_adjudicate", False))
        self.llm_band = judge_cfg.get("llm_band", [4.0, 6.0])

        lexicon = load_lexicon()
        self.positive = [(p["tag"], float(p["w"]), re.compile(p["re"], re.I))
                         for p in lexicon.get("positive", [])]
        self.negative = [(p["tag"], float(p["w"]), re.compile(p["re"], re.I))
                         for p in lexicon.get("negative", [])]
        self.hard_negative_tags = {t for t, w, _ in self.negative if w <= -6}
        # 事件编号（GW170817 之类）通常只是"和观测一致"的引用，单独看待
        self.event_tags = {"事件编号"}

        overrides = load_overrides()
        self.force_include = dict(overrides.get("force_include", {}))
        self.force_exclude = dict(overrides.get("force_exclude", {}))

    # ------------------------------------------------------------------ #
    def score_text(self, text: str, weight_multiplier: float) -> tuple[float, list[dict]]:
        hits: list[dict] = []
        total = 0.0
        for tag, w, pattern in self.positive:
            n = len(pattern.findall(text))
            if n:
                n = min(n, 3)
                total += w * n * weight_multiplier
                hits.append({"tag": tag, "w": w, "n": n})
        for tag, w, pattern in self.negative:
            n = len(pattern.findall(text))
            if n:
                n = min(n, 3)
                total += w * n * weight_multiplier
                hits.append({"tag": tag, "w": w, "n": n})
        return total, hits

    def evaluate(self, paper: dict) -> dict:
        title = normalize_text(paper.get("title", ""))
        abstract = normalize_text(paper.get("abstract", ""))
        s_title, hits_title = self.score_text(title, 3.0)
        s_abs, hits_abs = self.score_text(abstract, 1.0)
        score = round(s_title + s_abs, 1)

        positives = [h for h in hits_title + hits_abs if h["w"] > 0]
        negatives = [h for h in hits_title + hits_abs if h["w"] < 0]
        max_pos = max((h["w"] for h in positives), default=0)
        hard_neg = [h for h in negatives if h["tag"] in self.hard_negative_tags]

        # 证据去重（同一词在标题和摘要各命中一次只显示一次），标题命中排前面
        evidence: list[str] = []
        for h in hits_title + hits_abs:
            if h["w"] > 0 and h["tag"] not in evidence:
                evidence.append(h["tag"])

        centrality, role = self._centrality(hits_title, hits_abs, title, abstract)

        verdict = {
            "score": score,
            "centrality": centrality,
            "role": role,
            "evidence": evidence[:6],
            "negative_evidence": [h["tag"] for h in negatives][:4],
            "in_title": any(h["w"] > 0 for h in hits_title),
            "max_positive_weight": max_pos,
            "hard_negative": bool(hard_neg),
        }

        arxiv_id = paper["id"]
        if arxiv_id in self.force_exclude:
            verdict.update(included=False, confidence="excluded", mode="override_exclude",
                           note=str(self.force_exclude[arxiv_id] or "人工排除"))
            return verdict
        if arxiv_id in self.force_include:
            verdict.update(included=True, confidence="high", mode="override_include",
                           note=str(self.force_include[arxiv_id] or "人工收录"))
            return verdict

        # 硬性否决：命中重力波(流体)、地震波等，且没有任何高权重引力波词
        if hard_neg and max_pos < 8:
            verdict.update(included=False, confidence="excluded", mode="rule",
                           note="命中同名异义词（如 gravity wave），且无强引力波证据")
            return verdict

        # 必须有至少一个"核心词"（权重 >= 7）：引力波/探测器/PTA/事件编号/铃宕…
        # 只靠 graviton、tidal deformability 这类外围词的，不算引力波工作。
        has_core = max_pos >= 7
        included = score >= self.threshold and has_core and centrality >= 2
        confidence = "high" if score >= self.high_threshold else ("medium" if included else "low")
        if included:
            note = None
        elif not (score >= self.threshold):
            note = None
        elif not has_core:
            note = "仅有外围词命中，缺少核心证据"
        else:
            note = "引力波只是顺带提及（不在标题、也不在摘要开头），主体不是引力波"
        verdict.update(included=included, confidence=confidence, mode="rule", note=note)
        return verdict

    # ------------------------------------------------------------------ #
    @staticmethod
    def _sentences(text: str) -> list[str]:
        parts = re.split(r"(?<=[.!?])\s+", text or "")
        return [p for p in parts if p.strip()]

    def _centrality(self, hits_title, hits_abs, title: str, abstract: str) -> tuple[int, str]:
        """判断引力波在文中的角色，而不仅是"出现过没有"。

        主体（centrality >= 2）：
          - 标题里就有关键词（含事件编号）            +2
          - 摘要第一句就出现强关键词                  +2
          - 摘要前两句出现强关键词                    +1
          - 摘要中出现 2 个及以上不同的强关键词        +1
        顺带提及（centrality 0~1）：只在摘要后段出现，或仅引用 GW170817 之类的观测约束。
        """
        core_title = [h for h in hits_title if h["w"] >= 7]
        strong_tags = {h["tag"] for h in hits_abs
                       if h["w"] >= 7 and h["tag"] not in self.event_tags}

        def has_strong(text: str) -> bool:
            for tag, weight, pattern in self.positive:
                if weight < 7 or tag in self.event_tags:
                    continue
                if pattern.search(text):
                    return True
            return False

        sentences = self._sentences(abstract)
        first = sentences[0] if sentences else ""
        lead = " ".join(sentences[:2])

        score = 2 if core_title else 0
        if first and has_strong(first):
            score += 2
        elif lead and has_strong(lead):
            score += 1
        if len(strong_tags) >= 2:
            score += 1

        return score, ("主体" if score >= 2 else "顺带提及")

    # ------------------------------------------------------------------ #
    def gray_zone(self, papers: Iterable[dict]) -> list[dict]:
        lo, hi = self.llm_band
        out = []
        for p in papers:
            v = self.evaluate(p)
            if not v["included"] and lo <= v["score"] < hi and not v["hard_negative"]:
                out.append(p)
        return out

    def judge_all(self, papers: list[dict]) -> tuple[list[dict], list[dict]]:
        """返回 (收录, 排除) 两个列表，每篇都带上判定字段。"""
        included, excluded = [], []
        for paper in papers:
            verdict = self.evaluate(paper)
            paper.update({
                "gw_score": verdict["score"],
                "gw_confidence": verdict["confidence"],
                "gw_evidence": verdict["evidence"],
                "gw_negative_evidence": verdict["negative_evidence"],
                "judge_mode": verdict["mode"],
                "judge_note": verdict["note"],
            })
            (included if verdict["included"] else excluded).append(paper)

        if self.llm_adjudicate:
            included = self._llm_second_pass(included, excluded)

        included.sort(key=lambda p: (-p["gw_score"], p["id"]))
        log.info("判定：收录 %d 篇 / 排除 %d 篇（阈值 %.1f）",
                 len(included), len(excluded), self.threshold)
        return included, excluded

    def _llm_second_pass(self, included: list[dict], excluded: list[dict]) -> list[dict]:
        """可选：把灰色地带交给模型复核。默认关闭，保证结果可复现。"""
        try:
            from llm import LLMClient  # 延迟导入，避免无 key 时报错
        except Exception:
            log.warning("LLM 复核不可用，跳过")
            return included
        candidates = [p for p in excluded if 0 < p["gw_score"] and not p["judge_note"]]
        if not candidates:
            return included
        try:
            client = LLMClient()
            verdicts = client.classify_gw(candidates)
        except Exception as exc:
            log.warning("LLM 复核失败，保持规则结果：%s", exc)
            return included
        keep = {p["id"] for p in included}
        for paper in candidates:
            v = verdicts.get(paper["id"])
            if v and v.get("is_gw"):
                paper.update(gw_confidence="medium", judge_mode="llm",
                             judge_note=f"模型复核：{v.get('why', '')[:80]}")
                if paper["id"] not in keep:
                    included.append(paper)
                    keep.add(paper["id"])
        return included
