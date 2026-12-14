"""共享工具：路径、日志、HTTP、时间、JSON 读写。"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
ANNOUNCE_DIR = DATA_DIR / "announcements"
SITE_SRC = ROOT / "site"
SITE_OUT = ROOT / "_site"
STATE_FILE = DATA_DIR / "state.json"

log = logging.getLogger("gw")


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s  %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )


# --------------------------------------------------------------------------- #
# 配置 / 数据读写
# --------------------------------------------------------------------------- #
def load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: Path, data: Any) -> None:
    """原子写入，避免任务中断留下半个文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1, sort_keys=False)
        fh.write("\n")
    tmp.replace(path)


def load_settings() -> dict:
    return load_json(CONFIG_DIR / "settings.json", {})


def load_lexicon() -> dict:
    return load_json(CONFIG_DIR / "lexicon.json", {"positive": [], "negative": []})


def load_overrides() -> dict:
    data = load_json(CONFIG_DIR / "overrides.json", {}) or {}
    data.setdefault("force_include", {})
    data.setdefault("force_exclude", {})
    return data


def load_state() -> dict:
    state = load_json(STATE_FILE, {}) or {}
    state.setdefault("archived", [])
    state.setdefault("last_run", None)
    state.setdefault("failed_dates", [])
    return state


def save_state(state: dict) -> None:
    write_json(STATE_FILE, state)


# --------------------------------------------------------------------------- #
# 时间
# --------------------------------------------------------------------------- #
def madrid_now() -> datetime:
    return datetime.now(ZoneInfo("Europe/Madrid"))


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_announcement_label(text: str) -> date | None:
    """把 arXiv 页面的 'Wednesday, 2 December 2026' 解析成 date。"""
    for fmt in ("%A, %d %B %Y", "%a, %d %b %Y", "%d %B %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    return None


def parse_iso_date(text: str) -> date | None:
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


# --------------------------------------------------------------------------- #
# 文本
# --------------------------------------------------------------------------- #
_HYPHENS = re.compile(r"[\u2010-\u2015\u2212-]")
_WS = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """小写、连字符转空格、折叠空白——词典匹配前统一处理。"""
    if not text:
        return ""
    text = _HYPHENS.sub(" ", text.lower())
    return _WS.sub(" ", text).strip()


def has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def chunked(seq: Iterable, size: int) -> Iterable[list]:
    buf: list = []
    for item in seq:
        buf.append(item)
        if len(buf) >= size:
            yield buf
            buf = []
    if buf:
        yield buf


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
SESSION = requests.Session()


# --------------------------------------------------------------------------- #
# 限速：全局节流 + 自适应退避
#   所有请求都走 http_get，所以节流放在这一层，调用方不用各自 sleep 了。
#   遇到 429 就把间隔调大（最多 20 秒），成功几次后再慢慢降回来。
# --------------------------------------------------------------------------- #
_RATE = {"next_allowed": 0.0, "interval": None}


def _base_interval() -> float:
    return float(load_settings().get("request_delay_sec", 3.0))


def _interval() -> float:
    if _RATE["interval"] is None:
        _RATE["interval"] = _base_interval()
    return _RATE["interval"]


def _wait_for_slot() -> None:
    now = time.time()
    wait = _RATE["next_allowed"] - now
    if wait > 0:
        time.sleep(wait)
    _RATE["next_allowed"] = time.time() + _interval()


def _slow_down() -> None:
    _RATE["interval"] = min(20.0, _interval() * 1.5)


def _speed_up() -> None:
    _RATE["interval"] = max(_base_interval(), _interval() * 0.9)


def http_get(
    url: str,
    *,
    params: dict | None = None,
    timeout: int = 60,
    retries: int = 3,
    headers: dict | None = None,
) -> requests.Response:
    """带自适应退避重试的 GET。429/5xx/连接错误都会重试。

    每次请求前都会遵守全局节流间隔，所以调用方不需要再自己 sleep。
    """
    settings = load_settings()
    ua = settings.get("user_agent", "gw-daily/0.1")
    hdrs = {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}
    if headers:
        hdrs.update(headers)

    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        _wait_for_slot()
        try:
            resp = SESSION.get(url, params=params, headers=hdrs, timeout=timeout)
            if resp.status_code in (200, 203):
                resp.encoding = resp.encoding or "utf-8"
                _speed_up()
                return resp
            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                retry_after = resp.headers.get("Retry-After")
                backoff = min(60, 5 * 2 ** (attempt - 1))
                wait = max(backoff, float(retry_after) if retry_after and retry_after.isdigit() else 0)
                _slow_down()
                log.warning("HTTP %s：%s（第 %d/%d 次，%.0fs 后重试，当前间隔 %.0fs）",
                            resp.status_code, url, attempt, retries, wait, _interval())
                time.sleep(wait)
                last_exc = RuntimeError(f"HTTP {resp.status_code} for {url}")
                continue
            resp.raise_for_status()
        except requests.RequestException as exc:
            wait = min(60, 5 * 2 ** (attempt - 1))
            log.warning("请求失败：%s（第 %d/%d 次，%.0fs 后重试）%s",
                        url, attempt, retries, wait, exc)
            time.sleep(wait)
            last_exc = exc
    raise RuntimeError(f"放弃请求 {url}: {last_exc}")


def polite_sleep() -> None:
    """保留兼容：真正的节速已经在 http_get 里做了，这里不再额外等待。"""
    return


def env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}
