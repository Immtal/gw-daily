"""大模型调用（DeepSeek，OpenAI 兼容接口）。

只做两件事：把英文摘要翻成中文；可选地对灰色地带的论文做二次判定。
设计要点：
- 401/402（key 失效、余额不足）立即熔断，不再发无谓请求；
- 429/5xx 退避重试；
- 任何失败都不抛给主流程，由调用方降级为「待补译」。
"""

from __future__ import annotations

import json
import os
import re
import time

import requests

from common import has_cjk, load_settings, log

SYSTEM_TRANSLATE = (
    "你是专业的学术翻译，负责把理论物理与天体物理论文摘要译成简体中文。严格遵循：\n"
    "1) 只翻译，不总结、不解释、不补充原文没有的信息；\n"
    "2) 仪器名、缩写、事件编号保持原样（LIGO、Virgo、KAGRA、LISA、PTA、LVK、"
    "GWTC、BBH、BNS、GW170817、EMRI、arXiv 等）；\n"
    "3) 专业术语首次出现用「中文（English）」格式，之后只用中文；\n"
    "4) 数学符号、公式、数字、单位原样保留；\n"
    "5) 保持原文的段落顺序与逻辑，不要合并或拆分段落；\n"
    "6) 只输出译文正文，不要任何前言、标题或说明。"
)

SYSTEM_CLASSIFY = (
    "你是引力波领域的文献筛选助手。判断给定论文是否「以引力波为研究对象或核心工具」。"
    "注意：大气/海洋/流体中的 gravity wave（重力波）、地震 Rayleigh/Love 波、"
    "Alfvén 波都不是引力波；只是顺带提到一次引力波的论文也不算。"
    "只输出 JSON。"
)


class LLMUnavailable(RuntimeError):
    """调用不可用（key 无效、余额不足、服务异常）。"""


class LLMClient:
    def __init__(self, settings: dict | None = None):
        settings = settings or load_settings()
        cfg = settings.get("translation", {})
        self.api_key = (os.environ.get("LLM_API_KEY")
                        or os.environ.get("DEEPSEEK_API_KEY")
                        or "").strip()
        self.base_url = (cfg.get("base_url") or "https://api.deepseek.com").rstrip("/")
        self.model = cfg.get("model") or "deepseek-chat"
        self.timeout = int(cfg.get("timeout_sec", 90))
        self.retries = int(cfg.get("retries", 2))
        self.max_per_run = int(cfg.get("max_per_run", 80))
        self.enabled = bool(cfg.get("enabled", True))
        self.fatal_reason: str | None = None

    @property
    def available(self) -> bool:
        return self.enabled and bool(self.api_key) and self.fatal_reason is None

    # ------------------------------------------------------------------ #
    def _chat(self, messages: list[dict], *, max_tokens: int = 2000,
              temperature: float = 0.2) -> str:
        if self.fatal_reason:
            raise LLMUnavailable(self.fatal_reason)
        if not self.api_key:
            raise LLMUnavailable("未配置 LLM_API_KEY")

        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json"}

        last = ""
        for attempt in range(1, self.retries + 2):
            try:
                resp = requests.post(url, json=payload, headers=headers,
                                     timeout=self.timeout)
            except requests.RequestException as exc:
                last = f"网络错误：{exc}"
                log.warning("  模型请求异常（第 %d 次）：%s", attempt, exc)
                time.sleep(min(20, 3 * attempt))
                continue

            if resp.status_code == 200:
                try:
                    data = resp.json()
                    return (data["choices"][0]["message"]["content"] or "").strip()
                except (KeyError, IndexError, ValueError) as exc:
                    last = f"响应解析失败：{exc}"
                    log.warning("  %s，原始响应：%s", last, resp.text[:200])
                    continue

            if resp.status_code in (401, 402, 403):
                # key 无效 / 余额不足 / 无权限 —— 熔断
                self.fatal_reason = f"HTTP {resp.status_code}：{resp.text[:160]}"
                log.error("  模型接口拒绝（%s），本次运行停止翻译：%s",
                          resp.status_code, resp.text[:160])
                raise LLMUnavailable(self.fatal_reason)

            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                last = f"HTTP {resp.status_code}"
                wait = min(30, 5 * attempt)
                log.warning("  接口限流/异常（%s），%.0fs 后重试", resp.status_code, wait)
                time.sleep(wait)
                continue

            last = f"HTTP {resp.status_code}：{resp.text[:160]}"
            log.warning("  %s", last)
            time.sleep(2)

        raise LLMUnavailable(last or "调用失败")

    # ------------------------------------------------------------------ #
    def translate(self, english_abstract: str) -> str:
        text = (english_abstract or "").strip()
        if not text:
            raise LLMUnavailable("空摘要")
        out = self._chat(
            [{"role": "system", "content": SYSTEM_TRANSLATE},
             {"role": "user", "content": text}],
            max_tokens=max(600, min(4000, len(text) * 2)),
            temperature=0.1,
        )
        out = re.sub(r"^```.*?\n|```$", "", out, flags=re.S).strip()
        # 模型偶尔会在行首带空格/换行，中文正文里这些会变成突兀的空隙
        out = re.sub(r"[ \t]*\r?\n[ \t]*", "", out)
        if not has_cjk(out):
            raise LLMUnavailable("译文不含中文")
        if len(out) < max(20, len(text) * 0.2):
            raise LLMUnavailable("译文长度异常，疑似截断")
        for bad in ("抱歉", "无法翻译", "as an AI", "作为 AI"):
            if bad in out:
                raise LLMUnavailable(f"译文包含拒绝语：{bad}")
        return out

    def translate_many(self, papers: list[dict], limit: int | None = None) -> dict:
        """为缺少中文摘要的论文补译。返回统计。"""
        stats = {"ok": 0, "pending": 0, "failed": 0, "skipped": 0, "fatal": None}
        todo = [p for p in papers if not p.get("abstract_zh")]
        cap = limit if limit is not None else self.max_per_run
        if len(todo) > cap:
            stats["skipped"] = len(todo) - cap
            todo = todo[:cap]

        for n, paper in enumerate(todo, 1):
            if not self.available:
                paper["translation_status"] = "pending"
                stats["pending"] += 1
                continue
            try:
                paper["abstract_zh"] = self.translate(paper.get("abstract", ""))
                paper["translation_status"] = "ok"
                paper["translated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                stats["ok"] += 1
                if n % 5 == 0:
                    log.info("  翻译进度 %d/%d", n, len(todo))
            except LLMUnavailable as exc:
                paper["translation_status"] = "pending"
                if self.fatal_reason:
                    stats["fatal"] = self.fatal_reason
                    break
                stats["failed"] += 1
                log.warning("  翻译失败 %s：%s", paper.get("id"), exc)
        if todo:
            log.info("翻译：成功 %d，待补译 %d", stats["ok"], stats["pending"] + stats["failed"])
        return stats

    # ------------------------------------------------------------------ #
    def classify_gw(self, papers: list[dict]) -> dict:
        """可选：批量二次判定。返回 {arxiv_id: {is_gw, why}}。"""
        if not papers:
            return {}
        lines = []
        for i, p in enumerate(papers, 1):
            lines.append(f"[{i}] id={p['id']}\n标题：{p.get('title','')}\n"
                         f"摘要：{(p.get('abstract') or '')[:900]}")
        prompt = ("如果以引力波为研究对象或核心工具，is_gw 为 true。以下论文逐条判断，"
                  "严格输出 JSON 数组：[{\"id\":\"...\",\"is_gw\":true,\"why\":\"...\"}]\n\n"
                  + "\n\n".join(lines))
        raw = self._chat([{"role": "system", "content": SYSTEM_CLASSIFY},
                          {"role": "user", "content": prompt}],
                         max_tokens=2000, temperature=0.0)
        raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.S).strip()
        m = re.search(r"\[.*\]", raw, re.S)
        if not m:
            raise LLMUnavailable("模型未返回 JSON 数组")
        data = json.loads(m.group(0))
        out = {}
        for item in data:
            if isinstance(item, dict) and item.get("id"):
                out[str(item["id"]).strip()] = {
                    "is_gw": bool(item.get("is_gw")),
                    "why": str(item.get("why", ""))[:200],
                }
        return out
