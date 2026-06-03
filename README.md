# AIニュース デイリー収集スクリプト

複数のAI関連RSSフィードから **過去24時間以内** の記事だけを集め、
Claude API で日本語の見出し・要約・カテゴリを付けて、
ターミナル表示と Markdown ファイル保存を行います。

## 必要なもの

- [uv](https://docs.astral.sh/uv/)（依存パッケージは `uv run` 実行時に自動インストール）
- `ANTHROPIC_API_KEY`（日本語要約に使用。未設定でも収集・原文表示は動きます）

## 使い方

```bash
export ANTHROPIC_API_KEY=sk-ant-...
uv run ai_news.py
```

実行すると、ターミナルに一覧が表示され、`ai_news_YYYY-MM-DD.md` が保存されます。

## よく使うオプション

| オプション | 説明 | 既定値 |
| --- | --- | --- |
| `--hours N` | 何時間以内のニュースを集めるか | `24` |
| `--max-per-feed N` | 1フィードあたりの最大件数 | `15` |
| `--model NAME` | 使用する Claude モデル | `claude-sonnet-4-6` |
| `--output-dir DIR` | Markdown の保存先 | カレント |
| `--no-save` | Markdown を保存しない | |
| `--no-summary` | Claude 要約をスキップ（API不要・原文のまま） | |
| `--no-color` | ターミナルの色付けを無効化 | |

例:

```bash
# 直近12時間ぶんを ./archive に保存
uv run ai_news.py --hours 12 --output-dir ./archive

# APIを使わず収集だけ確認
uv run ai_news.py --no-summary
```

## 収集ソースの変更

`ai_news.py` 冒頭の `FEEDS` 辞書を編集すると、収集する RSS フィードを増減できます。

## 毎日自動で動かす（cron 例）

```cron
# 毎朝 8:00 に実行（要 ANTHROPIC_API_KEY を環境に設定）
0 8 * * * cd /home/test/AI_news && /home/test/.local/bin/uv run ai_news.py --no-color --output-dir ./archive >> ./archive/cron.log 2>&1
```
