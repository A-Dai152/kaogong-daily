#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公考晨读 · 昨日积累（官网源版）

数据源：中国政府网、新华网、半月谈网、人民网观点、求是网等公开页面；
可选：RSS（有 feed 时也能混用）。
流程：抓取昨天发布的条目 → 取正文片段 → 用开源成语词典从正文里挑成语 →
      可选调用免费 GLM-4-Flash 生成卡片（1 次/天）→ 模板兜底 → Server酱/PushPlus 推送。

用法：
  python scripts/daily.py --dry-run --no-llm      # 本地试跑，只打印
  python scripts/daily.py --date 2026-12-17       # 指定目标日期
"""
from __future__ import annotations

import argparse
import calendar
import gzip
import html
import json
import os
import re
import sys
import traceback
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import feedparser
import requests
import yaml
from lxml import html as lxml_html

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Asia/Shanghai")

# 分类 -> (卡片小标题, 最多条数)
CATEGORY_META: dict[str, tuple[str, int]] = {
    "时政": ("时政要闻", 5),
    "成语": ("成语/高频词", 5),
    "申论": ("申论金句", 3),
    "公告": ("招考公告", 3),
}
CATEGORY_ORDER = ["时政", "成语", "申论", "公告"]
PLACEHOLDER_HOSTS = ("RSS_HOST",)

SYSTEM_PROMPT = """你是公务员考试备考编辑。请根据用户提供的昨日官方媒体文章标题和片段，写一份「公考晨读」卡片正文。
硬性要求：
1. 只能使用提供的内容，不得补充、猜测或编造任何事实、数字、人名、出处。
2. 分节输出，固定小标题：**时政要闻**、**成语/高频词**、**申论金句**、**招考公告**（没有内容就省略该节）。
3. 时政最多 3 条，每条一句话要点，句末用括号注明来源名；成语最多 3 个，写「词条：释义/用法」；申论最多 2 句金句，注明适用主题；公告如有则列出。
4. 总字数不超过 400 字；不要写日期标题，不要写“以下是”，不要输出链接。
5. 没有可用内容时写「昨日暂无更新」。"""


@dataclass
class Item:
    source: str
    category: str
    title: str
    link: str
    published: datetime
    snippet: str


# ---------- 基础工具 ----------


def log(msg: str) -> None:
    now = datetime.now(TZ).strftime("%H:%M:%S")
    print(f"[{now}] {msg}", flush=True)


def clean_text(raw: str | None, limit: int | None = None) -> str:
    if not raw:
        return ""
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if limit and len(text) > limit:
        text = text[: max(0, limit - 1)].rstrip() + "…"
    return text


def entry_time(entry: Any) -> datetime | None:
    """把 feedparser 条目的发布时间转成北京时间。"""
    for key in ("published_parsed", "updated_parsed"):
        st = entry.get(key)
        if st:
            try:
                return datetime.fromtimestamp(calendar.timegm(st), tz=timezone.utc).astimezone(TZ)
            except Exception:
                pass
    for key in ("published", "updated"):
        raw = entry.get(key)
        if raw:
            try:
                dt = parsedate_to_datetime(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=TZ)
                return dt.astimezone(TZ)
            except Exception:
                pass
    return None


def entry_snippet(entry: Any, limit: int) -> str:
    raw = entry.get("summary") or ""
    if not raw:
        contents = entry.get("content") or []
        if contents:
            raw = contents[0].get("value", "") or ""
    if not raw:
        raw = entry.get("description") or ""
    return clean_text(raw, limit)


def parse_feed_items(feed: Any, source: dict[str, Any], target: date, snippet_chars: int) -> list[Item]:
    name = str(source.get("name") or "未知来源")
    category = str(source.get("category") or "时政")
    if category not in CATEGORY_META:
        log(f"未知分类 {category}（{name}），按「时政」处理")
        category = "时政"
    out: list[Item] = []
    for entry in feed.entries:
        dt = entry_time(entry)
        if dt is None or dt.date() != target:
            continue
        title = clean_text(entry.get("title", ""))
        if not title:
            continue
        link = str(entry.get("link") or "").strip()
        snippet = entry_snippet(entry, snippet_chars)
        out.append(Item(name, category, title, link, dt, snippet))
    out.sort(key=lambda x: x.published, reverse=True)
    return out


def decode_html(raw: bytes, content_type: str = "") -> str:
    candidates: list[str] = []
    m = re.search(r"charset=([\w-]+)", content_type, re.I)
    if m:
        candidates.append(m.group(1))
    m = re.search(rb"<meta[^>]+charset=[\"']?\s*([\w-]+)", raw[:5000], re.I)
    if m:
        candidates.append(m.group(1).decode("ascii", "ignore"))
    candidates.extend(["utf-8", "gb18030"])
    for enc in candidates:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def http_get_text(session: requests.Session, url: str, timeout: int) -> str:
    resp = session.get(url, timeout=timeout)
    resp.raise_for_status()
    return decode_html(resp.content, resp.headers.get("Content-Type", ""))


def url_date(url: str) -> date | None:
    """从常见官媒 URL 中提取发布日期。"""
    patterns = (
        r"/n1/(20\d{2})/(\d{1,2})(\d{2})/",   # 人民网: /n1/2026/1217/...
        r"/(20\d{2})(\d{2})(\d{2})/",          # 新华网/半月谈/求是: /20261217/...
    )
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            try:
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                return None
    return None


def parse_any_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value / 1000 if value > 10_000_000_000 else value, tz=TZ).date()
        except Exception:
            return None
    s = str(value).strip()
    m = re.search(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


# ---------- 官网列表 / 正文 ----------


def discover_html_links(page_html: str, base_url: str, target: date, max_items: int) -> list[tuple[str, str]]:
    doc = lxml_html.fromstring(page_html)
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for a in doc.xpath("//a[@href]"):
        href = str(a.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        full = urljoin(base_url, href).split("#")[0]
        if not full.startswith(("http://", "https://")):
            continue
        if url_date(full) != target:
            continue
        title = clean_text(a.text_content())
        if len(title) < 8:
            continue
        if full in seen:
            continue
        seen.add(full)
        out.append((title, full))
        if len(out) >= max_items:
            break
    return out


def discover_json_links(text: str, source: dict[str, Any], base_url: str, target: date, max_items: int) -> list[tuple[str, str]]:
    data = json.loads(text)
    items: list[Any] = []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("data", "list", "items", "result", "records"):
            val = data.get(key)
            if isinstance(val, list):
                items = val
                break
            if isinstance(val, dict):
                for key2 in ("list", "items", "records"):
                    if isinstance(val.get(key2), list):
                        items = val[key2]
                        break
            if items:
                break
    if not items:
        return []

    title_field = str(source.get("title_field") or "title")
    url_field = str(source.get("url_field") or "url")
    date_field = str(source.get("date_field") or "date")
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        if parse_any_date(it.get(date_field)) != target:
            continue
        title = clean_text(str(it.get(title_field) or ""))
        link = str(it.get(url_field) or "").strip()
        if not link or len(title) < 4:
            continue
        full = urljoin(base_url, link).split("#")[0]
        if full in seen:
            continue
        seen.add(full)
        out.append((title, full))
        if len(out) >= max_items:
            break
    return out


def fetch_article_text(session: requests.Session, url: str, timeout: int, max_chars: int) -> str:
    try:
        page_html = http_get_text(session, url, timeout)
        doc = lxml_html.fromstring(page_html)
        for bad in doc.xpath("//script|//style|//noscript"):
            bad.drop_tree()
        paras = [clean_text(p.text_content()) for p in doc.xpath("//p")]
        body = " ".join(p for p in paras if len(p) >= 12)
        if len(body) < 80:
            meta = doc.xpath("//meta[@name='description']/@content") or doc.xpath("//meta[@property='og:description']/@content")
            body = clean_text(" ".join(meta))
        return body[:max_chars]
    except Exception as exc:
        log(f"正文抓取失败 {url}: {exc}")
        return ""


# ---------- 成语 ----------


def load_idioms(path: Path) -> dict[str, str]:
    try:
        out: dict[str, str] = {}
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip() or line.startswith("#"):
                    continue
                parts = line.rstrip("\n").split("\t", 2)
                if len(parts) == 3 and parts[0] and parts[2]:
                    out[parts[0]] = parts[2]
                elif len(parts) == 2 and parts[0]:
                    out[parts[0]] = parts[1]
        return out
    except FileNotFoundError:
        log(f"成语词典不存在：{path}")
        return {}
    except Exception as exc:
        log(f"成语词典读取失败：{exc}")
        return {}


SENTENCE_BOUNDARIES = "。！？!?；;\n"


def sentence_around(text: str, start: int, end: int) -> str:
    left = max(text.rfind(ch, 0, start) for ch in SENTENCE_BOUNDARIES) + 1
    rights = [i for i in (text.find(ch, end) for ch in SENTENCE_BOUNDARIES) if i != -1]
    right = min(rights) + 1 if rights else len(text)
    return text[left:right].strip()


def extract_idioms(corpus: list[tuple[str, str, str]], lexicon: dict[str, str], limit: int,
                   snippet_chars: int, published: datetime) -> list[Item]:
    counts: dict[str, int] = {}
    first: dict[str, tuple[str, str, str]] = {}
    order: list[str] = []
    for source, link, text in corpus:
        n = len(text)
        for i in range(0, max(0, n - 3)):
            word = text[i:i + 4]
            if word not in lexicon:
                continue
            counts[word] = counts.get(word, 0) + 1
            if word not in first:
                first[word] = (sentence_around(text, i, i + 4), source, link)
                order.append(word)
    idx = {w: i for i, w in enumerate(order)}
    ranked = sorted(order, key=lambda w: (-counts[w], idx[w]))[:limit]
    out: list[Item] = []
    for word in ranked:
        sent, source, link = first[word]
        expl = clean_text(lexicon[word], snippet_chars)
        sent = sent.strip()
        if len(sent) > 60:
            sent = sent[:59].rstrip() + "…"
        snippet = f"{expl}｜例句：{sent}" if sent else expl
        out.append(Item(source, "成语", word, link, published, snippet[:snippet_chars]))
    return out


# ---------- 抓取汇总 ----------


def is_placeholder(url: str) -> bool:
    return not url or any(p in url for p in PLACEHOLDER_HOSTS)


def collect(config: dict[str, Any], target: date) -> tuple[list[Item], int]:
    sources = config.get("sources") or []
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) kaogong-daily/2.0"})
    timeout = int(config.get("http_timeout", 20))
    default_max = int(config.get("max_per_source", 2))
    snippet_chars = int(config.get("snippet_chars", 150))
    article_chars = int(config.get("article_chars", 2000))
    noon = datetime.combine(target, time(12, 0), tzinfo=TZ)

    items: list[Item] = []
    corpus: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    configured = 0

    for src in sources:
        if not isinstance(src, dict):
            continue
        if src.get("enabled") is False:
            log(f"跳过已禁用来源：{src.get('name', '?')}")
            continue
        name = str(src.get("name") or "未知来源")
        category = str(src.get("category") or "时政")
        if category not in CATEGORY_META:
            log(f"未知分类 {category}（{name}），按「时政」处理")
            category = "时政"
        stype = str(src.get("type") or "rss").lower()
        url = str(src.get("url") or "").strip()
        if is_placeholder(url) or not url.startswith(("http://", "https://")):
            log(f"跳过未配置来源：{name}")
            continue
        configured += 1
        max_items = int(src.get("max_items", default_max))

        try:
            if stype == "rss":
                resp = session.get(url, timeout=timeout)
                resp.raise_for_status()
                feed = feedparser.parse(resp.content)
                if getattr(feed, "bozo", False) and not feed.entries:
                    log(f"解析失败 {name}: {getattr(feed, 'bozo_exception', '未知错误')}")
                    continue
                got = parse_feed_items(feed, src, target, snippet_chars)[:max_items]
                fresh = 0
                for it in got:
                    key = it.link or it.title
                    if key in seen:
                        continue
                    seen.add(key)
                    items.append(it)
                    fresh += 1
                log(f"{name}: 源共 {len(feed.entries)} 条，昨日 {len(got)} 条，新增 {fresh} 条")

            elif stype in ("html_links", "json_list"):
                page_text = http_get_text(session, url, timeout)
                if stype == "html_links":
                    found = discover_html_links(page_text, url, target, max_items)
                else:
                    found = discover_json_links(page_text, src, url, target, max_items)
                got = 0
                for title, link in found:
                    if link in seen:
                        continue
                    seen.add(link)
                    article = ""
                    if src.get("fetch_article", True):
                        article = fetch_article_text(session, link, timeout, article_chars)
                    snippet = clean_text(article, snippet_chars) if article else ""
                    items.append(Item(name, category, title, link, noon, snippet))
                    if article:
                        corpus.append((name, link, article))
                    got += 1
                log(f"{name}: 昨日 {got} 条")

            else:
                log(f"未知来源类型 {stype}（{name}），跳过")
        except Exception as exc:  # 单个源失败不影响其他源
            log(f"抓取失败 {name}: {exc}")

    # 从正文里提取成语
    idioms_cfg = config.get("idioms") or {}
    if idioms_cfg.get("enabled", True) and corpus:
        limit = int(idioms_cfg.get("limit", 3))
        dict_path = ROOT / str(idioms_cfg.get("dict_file", "data/idioms.tsv.gz"))
        lexicon = load_idioms(dict_path)
        if lexicon:
            idiom_items = extract_idioms(corpus, lexicon, limit, snippet_chars, noon)
            log(f"成语: 从 {len(corpus)} 篇正文里选出 {len(idiom_items)} 个")
            items.extend(idiom_items)

    # 按分类限条数
    out: list[Item] = []
    for cat in CATEGORY_ORDER:
        group = [i for i in items if i.category == cat]
        if cat != "成语":
            group = sorted(group, key=lambda x: x.published, reverse=True)
        out.extend(group[: CATEGORY_META[cat][1]])
    return out, configured


# ---------- 组装 / 推送 ----------


def build_context(items: list[Item], max_chars: int = 3000) -> str:
    lines: list[str] = []
    for cat in CATEGORY_ORDER:
        group = [i for i in items if i.category == cat]
        if not group:
            continue
        lines.append(f"## {CATEGORY_META[cat][0]}")
        for it in group:
            lines.append(f"- [{it.source}] {it.title}｜{it.snippet}")
    text = "\n".join(lines)
    if len(text) > max_chars:
        cut = text[:max_chars]
        text = (cut.rsplit("\n", 1)[0] if "\n" in cut else cut) + "\n…"
    return text


def render_fallback(items: list[Item]) -> str:
    if not items:
        return "昨日暂无更新。"
    lines: list[str] = []
    for cat in CATEGORY_ORDER:
        group = [i for i in items if i.category == cat]
        if not group:
            continue
        if lines:
            lines.append("")
        lines.append(f"**{CATEGORY_META[cat][0]}**")
        for n, it in enumerate(group, 1):
            lines.append(f"{n}. {it.title}（{it.source}）")
            if it.snippet:
                lines.append(f"   {it.snippet}")
    return "\n".join(lines)


def build_links(items: list[Item], max_links: int = 12) -> str:
    seen: set[str] = set()
    rows: list[str] = []
    for it in items:
        if it.category == "成语" or not it.link or it.link in seen:
            continue
        seen.add(it.link)
        rows.append(f"- [{it.title}]({it.link})（{it.source}）")
        if len(rows) >= max_links:
            break
    return "\n".join(rows)


def strip_fence(text: str) -> str:
    t = text.strip()
    m = re.match(r"^```[a-zA-Z]*\s*\n(.*)\n```$", t, re.S)
    return m.group(1).strip() if m else t


def summarize_with_zhipu(context: str, target: date) -> str | None:
    api_key = os.environ.get("ZHIPU_API_KEY", "").strip()
    if not api_key:
        return None
    model = os.environ.get("ZHIPU_MODEL", "glm-4-flash").strip() or "glm-4-flash"
    url = os.environ.get("ZHIPU_API_URL", "https://open.bigmodel.cn/api/paas/v4/chat/completions").strip()
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"目标日期：{target.isoformat()}\n昨日内容：\n{context}"},
        ],
        "temperature": 0.3,
        "max_tokens": 600,
        "stream": False,
    }
    try:
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=60,
        )
        if resp.status_code != 200:
            log(f"AI 总结失败（HTTP {resp.status_code}），改用模板：{resp.text[:160]}")
            return None
        data = resp.json()
        usage = data.get("usage")
        if usage:
            log(f"AI 用量：{json.dumps(usage, ensure_ascii=False)}")
        content = str(data["choices"][0]["message"]["content"]).strip()
        content = strip_fence(content)
        if not content:
            log("AI 返回空内容，改用模板")
            return None
        return content
    except Exception as exc:
        log(f"AI 总结异常，改用模板：{exc}")
        return None


def serverchan_url(sendkey: str) -> str:
    key = sendkey.strip()
    if key.startswith("sctp"):
        m = re.match(r"sctp(\d+)t", key)
        if not m:
            raise ValueError("SendKey 格式不对（sctp 开头但缺少数字 uid）")
        return f"https://{m.group(1)}.push.ft07.com/send/{key}.send"
    return f"https://sctapi.ftqq.com/{key}.send"


def send_serverchan(sendkey: str, title: str, desp: str) -> None:
    url = serverchan_url(sendkey)
    resp = requests.post(url, data={"title": title, "desp": desp}, timeout=30)
    resp.raise_for_status()
    try:
        data = resp.json()
    except Exception:
        data = None
    if not isinstance(data, dict) or data.get("code") != 0:
        raise RuntimeError(f"Server酱返回异常：{resp.status_code} {resp.text[:200]}")
    log("Server酱推送成功")


def send_pushplus(token: str, title: str, desp: str) -> None:
    resp = requests.post(
        "https://www.pushplus.plus/send",
        json={"token": token, "title": title, "content": desp, "template": "markdown"},
        timeout=30,
    )
    resp.raise_for_status()
    try:
        data = resp.json()
    except Exception:
        data = None
    if not isinstance(data, dict) or data.get("code") != 200:
        raise RuntimeError(f"PushPlus返回异常：{resp.status_code} {resp.text[:200]}")
    log("PushPlus推送成功")


def push_message(title: str, desp: str) -> None:
    sendkey = os.environ.get("SENDKEY", "").strip()
    pushplus = os.environ.get("PUSHPLUS_TOKEN", "").strip()
    errors: list[str] = []
    if sendkey:
        try:
            send_serverchan(sendkey, title, desp)
            return
        except Exception as exc:
            log(f"Server酱失败：{exc}")
            errors.append(f"Server酱: {exc}")
    if pushplus:
        try:
            send_pushplus(pushplus, title, desp)
            return
        except Exception as exc:
            log(f"PushPlus失败：{exc}")
            errors.append(f"PushPlus: {exc}")
    if not sendkey and not pushplus:
        raise RuntimeError("未配置 SENDKEY 或 PUSHPLUS_TOKEN，无法推送（可加 --dry-run 只打印）")
    raise RuntimeError("全部推送通道失败：" + "；".join(errors))


def load_config(path: str | Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError("config.yaml 顶层必须是对象")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="公考晨读 · 昨日积累")
    parser.add_argument("--config", default=str(ROOT / "config.yaml"), help="配置文件路径")
    parser.add_argument("--date", help="目标日期 YYYY-MM-DD（默认昨天）")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不推送")
    parser.add_argument("--no-llm", action="store_true", help="不调用 AI，走模板")
    args = parser.parse_args(argv)

    if args.date:
        try:
            target = date.fromisoformat(args.date)
        except ValueError:
            parser.error("--date 格式应为 YYYY-MM-DD")
    else:
        target = (datetime.now(TZ) - timedelta(days=1)).date()

    config = load_config(args.config)
    items, configured = collect(config, target)
    if configured == 0:
        log("config.yaml 里没有可用的来源（检查 sources 配置）")
        return 0 if args.dry_run else 2

    mode = "模板"
    body = render_fallback(items)
    if items and not args.no_llm and os.environ.get("ZHIPU_API_KEY", "").strip():
        ai = summarize_with_zhipu(build_context(items, int(config.get("max_context_chars", 3000))), target)
        if ai:
            body = ai
            mode = "AI"

    title = f"公考晨读 · {target:%m-%d}"
    links = build_links(items)
    desp = body + (f"\n\n---\n**原文链接**\n{links}" if links else "")

    print("=" * 48)
    print(f"{title}（{mode}，{len(items)} 条）")
    print("-" * 48)
    print(desp)
    print("=" * 48)

    if args.dry_run:
        return 0
    push_message(title, desp)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        sys.exit(1)
