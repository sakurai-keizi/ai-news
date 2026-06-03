#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "feedparser>=6.0.11",
#     "anthropic>=0.40.0",
# ]
# ///
"""AIニュースを自動収集して日本語で要約するデイリースクリプト.

複数のAI関連RSSフィードから「過去24時間以内」の記事だけを集め、
Claude API で日本語の見出しと要約を生成し、ターミナル表示と
Markdownファイル保存を行う。

使い方:
    export ANTHROPIC_API_KEY=sk-ant-...
    uv run ai_news.py
    uv run ai_news.py --hours 12 --output-dir ./archive
"""

from __future__ import annotations

import argparse
import calendar
import datetime as dt
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from html import unescape

import feedparser

# ---------------------------------------------------------------------------
# 設定: ここのフィードを増減すれば収集ソースを変えられる
# ---------------------------------------------------------------------------
FEEDS: dict[str, str] = {
    "TechCrunch AI": "https://techcrunch.com/category/artificial-intelligence/feed/",
    "The Verge AI": "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
    "VentureBeat AI": "https://venturebeat.com/category/ai/feed/",
    "Ars Technica": "https://feeds.arstechnica.com/arstechnica/technology-lab",
    "MIT Tech Review AI": "https://www.technologyreview.com/topic/artificial-intelligence/feed/",
    "Wired AI": "https://www.wired.com/feed/tag/ai/latest/rss",
    "Google Research": "https://research.google/blog/rss/",
    "Hugging Face Blog": "https://huggingface.co/blog/feed.xml",
}

DEFAULT_MODEL = "claude-sonnet-4-6"
MAX_SUMMARY_INPUT_CHARS = 1200  # Claudeに渡す各記事の本文上限


# ---------------------------------------------------------------------------
# データ構造
# ---------------------------------------------------------------------------
@dataclass
class Article:
    source: str
    title: str
    link: str
    published_utc: dt.datetime
    raw_summary: str
    title_ja: str = ""
    summary_ja: str = ""
    category: str = ""


@dataclass
class Stats:
    feeds_ok: int = 0
    feeds_failed: list[str] = field(default_factory=list)
    total_seen: int = 0


# ---------------------------------------------------------------------------
# ユーティリティ
# ---------------------------------------------------------------------------
def strip_html(text: str) -> str:
    """RSSのsummaryからHTMLタグを除去してプレーンテキスト化する."""
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def entry_datetime_utc(entry) -> dt.datetime | None:
    """RSSエントリの公開日時をUTC datetimeで返す。取得できなければNone."""
    for key in ("published_parsed", "updated_parsed"):
        struct = entry.get(key)
        if struct:
            # struct_time(UTC) -> epoch -> aware datetime
            return dt.datetime.fromtimestamp(calendar.timegm(struct), tz=dt.timezone.utc)
    return None


# ---------------------------------------------------------------------------
# 収集
# ---------------------------------------------------------------------------
def collect_articles(hours: int, max_per_feed: int, stats: Stats) -> list[Article]:
    """全フィードを巡回し、指定時間以内の記事を集める."""
    now = dt.datetime.now(tz=dt.timezone.utc)
    cutoff = now - dt.timedelta(hours=hours)
    articles: list[Article] = []

    for source, url in FEEDS.items():
        try:
            parsed = feedparser.parse(url)
        except Exception as exc:  # noqa: BLE001 - ネットワーク系は握りつぶして継続
            stats.feeds_failed.append(f"{source} ({exc})")
            continue

        if parsed.bozo and not parsed.entries:
            stats.feeds_failed.append(f"{source} (解析失敗)")
            continue

        stats.feeds_ok += 1
        kept = 0
        for entry in parsed.entries:
            stats.total_seen += 1
            published = entry_datetime_utc(entry)
            if published is None or published < cutoff:
                continue  # 日時不明 or 24時間より古い記事は除外
            articles.append(
                Article(
                    source=source,
                    title=strip_html(entry.get("title", "(無題)")),
                    link=entry.get("link", ""),
                    published_utc=published,
                    raw_summary=strip_html(entry.get("summary", ""))[:MAX_SUMMARY_INPUT_CHARS],
                )
            )
            kept += 1
            if kept >= max_per_feed:
                break

    # 新しい順
    articles.sort(key=lambda a: a.published_utc, reverse=True)
    return articles


# ---------------------------------------------------------------------------
# Claudeによる日本語要約
# ---------------------------------------------------------------------------
def _extract_json(text: str) -> list[dict]:
    """Claudeの応答からJSON配列を取り出す（コードフェンス対応）."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("["), text.rfind("]")
    if start != -1 and end != -1:
        text = text[start : end + 1]
    return json.loads(text)


def summarize_with_claude(articles: list[Article], model: str) -> None:
    """記事リストをまとめてClaudeに渡し、日本語の見出し/要約/カテゴリを付与する."""
    import anthropic

    client = anthropic.Anthropic()  # ANTHROPIC_API_KEY を環境変数から読む

    payload = [
        {
            "index": i,
            "source": a.source,
            "title": a.title,
            "summary": a.raw_summary,
        }
        for i, a in enumerate(articles)
    ]

    system = (
        "あなたはAI業界専門のニュース編集者です。与えられた英語のニュース記事リストを"
        "日本のエンジニア向けに日本語でまとめます。各記事について、簡潔で具体的な日本語の"
        "見出し(title_ja)、2〜3文の日本語要約(summary_ja)、カテゴリ(category: "
        "「モデル」「製品」「研究」「資金調達」「規制・倫理」「業界動向」のいずれか)を作成してください。"
        "誇張や憶測は避け、原文の事実に忠実にしてください。"
    )
    user = (
        "次のJSON配列の各記事を日本語化してください。出力は同じindexを持つJSON配列のみとし、"
        '各要素は {"index", "title_ja", "summary_ja", "category"} を含めてください。'
        "JSON以外の文章は出力しないでください。\n\n"
        + json.dumps(payload, ensure_ascii=False)
    )

    message = client.messages.create(
        model=model,
        max_tokens=4096,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    text = "".join(block.text for block in message.content if block.type == "text")
    results = _extract_json(text)

    by_index = {int(r["index"]): r for r in results if "index" in r}
    for i, article in enumerate(articles):
        r = by_index.get(i, {})
        article.title_ja = r.get("title_ja", "") or article.title
        article.summary_ja = r.get("summary_ja", "") or article.raw_summary
        article.category = r.get("category", "その他")


# ---------------------------------------------------------------------------
# 出力
# ---------------------------------------------------------------------------
COLORS = {
    "bold": "\033[1m",
    "dim": "\033[2m",
    "cyan": "\033[36m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "reset": "\033[0m",
}


def _c(key: str, use_color: bool) -> str:
    return COLORS[key] if use_color else ""


def to_jst(d: dt.datetime) -> dt.datetime:
    return d.astimezone(dt.timezone(dt.timedelta(hours=9)))


def print_terminal(articles: list[Article], hours: int, stats: Stats, use_color: bool) -> None:
    R = lambda k: _c(k, use_color)  # noqa: E731
    today = to_jst(dt.datetime.now(tz=dt.timezone.utc)).strftime("%Y-%m-%d %H:%M JST")
    print()
    print(f"{R('bold')}{R('cyan')}🗞  AIニュース ダイジェスト{R('reset')}  {R('dim')}({today}){R('reset')}")
    print(f"{R('dim')}過去{hours}時間 / {len(articles)}件 / 取得フィード {stats.feeds_ok}件{R('reset')}")
    print("=" * 64)

    if not articles:
        print(f"{R('yellow')}該当する新着ニュースはありませんでした。{R('reset')}")
        return

    for i, a in enumerate(articles, 1):
        when = to_jst(a.published_utc).strftime("%m/%d %H:%M")
        cat = f"[{a.category}]" if a.category else ""
        title = a.title_ja or a.title
        print()
        print(f"{R('bold')}{i:2d}. {title}{R('reset')} {R('yellow')}{cat}{R('reset')}")
        print(f"    {R('dim')}{a.source} ・ {when} JST{R('reset')}")
        if a.summary_ja:
            print(f"    {a.summary_ja}")
        print(f"    {R('green')}{a.link}{R('reset')}")

    if stats.feeds_failed:
        print()
        print(f"{R('dim')}※ 取得できなかったフィード: {', '.join(stats.feeds_failed)}{R('reset')}")


def build_markdown(articles: list[Article], hours: int, stats: Stats) -> str:
    now_jst = to_jst(dt.datetime.now(tz=dt.timezone.utc))
    lines = [
        f"# AIニュース ダイジェスト ({now_jst.strftime('%Y-%m-%d')})",
        "",
        f"- 生成日時: {now_jst.strftime('%Y-%m-%d %H:%M JST')}",
        f"- 対象期間: 過去{hours}時間",
        f"- 件数: {len(articles)}件 (取得フィード {stats.feeds_ok}件)",
        "",
    ]
    if not articles:
        lines.append("該当する新着ニュースはありませんでした。")
        return "\n".join(lines)

    # カテゴリごとにまとめる
    by_cat: dict[str, list[Article]] = {}
    for a in articles:
        by_cat.setdefault(a.category or "その他", []).append(a)

    for cat, items in by_cat.items():
        lines.append(f"## {cat}")
        lines.append("")
        for a in items:
            when = to_jst(a.published_utc).strftime("%Y-%m-%d %H:%M JST")
            title = a.title_ja or a.title
            lines.append(f"### [{title}]({a.link})")
            lines.append("")
            lines.append(f"*{a.source} ・ {when}*")
            lines.append("")
            if a.summary_ja:
                lines.append(a.summary_ja)
                lines.append("")
    if stats.feeds_failed:
        lines.append("---")
        lines.append(f"> 取得できなかったフィード: {', '.join(stats.feeds_failed)}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# メイン
# ---------------------------------------------------------------------------
def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="AIニュースを24時間以内で収集して日本語要約する")
    p.add_argument("--hours", type=int, default=24, help="何時間以内のニュースを集めるか (既定: 24)")
    p.add_argument("--max-per-feed", type=int, default=15, help="1フィードあたりの最大取得件数 (既定: 15)")
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"使用するClaudeモデル (既定: {DEFAULT_MODEL})")
    p.add_argument("--output-dir", default=".", help="Markdownの保存先ディレクトリ (既定: カレント)")
    p.add_argument("--no-save", action="store_true", help="Markdownを保存しない")
    p.add_argument("--no-summary", action="store_true", help="Claude要約をスキップ（API不要・原文のまま）")
    p.add_argument("--no-color", action="store_true", help="ターミナル出力の色付けを無効化")
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    use_color = sys.stdout.isatty() and not args.no_color

    stats = Stats()
    print(f"{_c('dim', use_color)}フィードを収集中…{_c('reset', use_color)}", file=sys.stderr)
    articles = collect_articles(args.hours, args.max_per_feed, stats)

    if articles and not args.no_summary:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            print(
                "ANTHROPIC_API_KEY が設定されていません。要約をスキップします"
                "（--no-summary で抑制できます）。",
                file=sys.stderr,
            )
        else:
            print(
                f"{_c('dim', use_color)}Claude ({args.model}) で {len(articles)}件を要約中…"
                f"{_c('reset', use_color)}",
                file=sys.stderr,
            )
            try:
                summarize_with_claude(articles, args.model)
            except Exception as exc:  # noqa: BLE001
                print(f"要約に失敗しました（原文で続行）: {exc}", file=sys.stderr)

    print_terminal(articles, args.hours, stats, use_color)

    if not args.no_save:
        os.makedirs(args.output_dir, exist_ok=True)
        fname = f"ai_news_{to_jst(dt.datetime.now(tz=dt.timezone.utc)).strftime('%Y-%m-%d')}.md"
        path = os.path.join(args.output_dir, fname)
        with open(path, "w", encoding="utf-8") as f:
            f.write(build_markdown(articles, args.hours, stats))
        print(f"\n{_c('dim', use_color)}💾 保存しました: {path}{_c('reset', use_color)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
