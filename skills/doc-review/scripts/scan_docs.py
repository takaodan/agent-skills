"""日本語Markdown文書の校閲補助として固有パス・リンク切れ・コメント文末・長文候補を機械抽出。

検査対象は Markdown ファイル（*.md、文書内のコードブロックを含む）のみとし、
.py や .sh 等のソースファイル単体は直接の検査対象としない。
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import socket
import sys
from typing import Sequence

# ディレクトリ再帰走査時に既定で除外する管理・依存ディレクトリ名
IGNORED_DIR_NAMES = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    "dist",
    "build",
    "vendor",
}

# プレースホルダーとして許容する代表的なユーザー名・ホスト名
ALLOWED_USER_PLACEHOLDERS = {
    "user",
    "username",
    "your-user",
    "your_user",
    "example",
    "ubuntu",
    "root",
    "admin",
    "developer",
    "runner",
    "app",
}

ALLOWED_ENV_IDENTIFIERS = ALLOWED_USER_PLACEHOLDERS | {
    "localhost",
    "worker-host",
    "example-host",
}

# Unix / macOS / Windows のユーザーホーム絶対パス検出
HOME_PATH_PATTERNS = (
    re.compile(r"/home/([A-Za-z0-9._-]+)(?=/|$|[\s`'\"”’)>\]])"),
    re.compile(r"/Users/([A-Za-z0-9._-]+)(?=/|$|[\s`'\"”’)>\]])"),
    re.compile(r"[A-Za-z]:\\Users\\([A-Za-z0-9._-]+)(?=\\|$|[\s`'\"”’)>\]])"),
)

# インラインコードを除外した後の Markdown リンク抽出
INLINE_CODE_RE = re.compile(r"`[^`]*`")
MARKDOWN_LINK_RE = re.compile(r"!?\[([^\]]*)\]\(([^)]+)\)")

# `#` コメントを使う代表的なコードブロック言語
HASH_COMMENT_LANGS = {
    "bash",
    "sh",
    "shell",
    "zsh",
    "console",
    "python",
    "py",
    "yaml",
    "yml",
    "toml",
    "conf",
    "ini",
    "dockerfile",
    "env",
    "dotenv",
}

# コードコメント末尾で避ける動詞・助動詞の終止パターン
BAD_COMMENT_ENDING_RE = re.compile(
    r"(?:する|します|した|しない|できる|できます|です|ます|である|だ|こと|ください)[。．]?$"
)
HIRAGANA_KATAKANA_KANJI_RE = re.compile(r"[ぁ-んァ-ヶ一-龠々]")

# 地の文の単調さ検出に使う文末カテゴリ
SENTENCE_SPLIT_RE = re.compile(r"[^。！？!?]+[。！？!?]")
ENDING_PATTERNS = (
    ("敬体（〜ます。）", re.compile(r"ます[。．]$")),
    ("敬体（〜です。）", re.compile(r"です[。．]$")),
    ("常体否定（〜ない。）", re.compile(r"ない[。．]$")),
    ("常体断定（〜である／だ。）", re.compile(r"(?:である|だ)[。．]$")),
    ("常体動詞終止", re.compile(r"[うくぐすつぬぶむる][。．]$")),
)

VALID_SEVERITIES = {"P0", "P1", "P2"}
DEFAULT_MAX_SENTENCE_CHARS = 120
MONOTONOUS_STREAK_LIMIT = 3


@dataclass(frozen=True)
class Finding:
    """機械検査の検出結果1件。"""

    severity: str
    rule: str
    path: str
    line: int
    message: str


def runtime_sensitive_tokens() -> list[tuple[str, str]]:
    """実行環境のユーザー名・ホームパス・ホスト名を動的に取得。"""
    tokens: list[tuple[str, str]] = []

    home_str = str(Path.home())
    if home_str and home_str not in ("/", "/root"):
        tokens.append(("現在のホーム絶対パス", home_str))

    for env_key in ("USER", "LOGNAME", "USERNAME"):
        user_val = os.environ.get(env_key, "").strip()
        if len(user_val) >= 3 and user_val.lower() not in ALLOWED_ENV_IDENTIFIERS:
            tokens.append(("実行環境のユーザー名", user_val))
            break

    hostname = socket.gethostname().strip()
    short_host = hostname.split(".")[0]
    for label, candidate in (("実行環境のホスト名", hostname), ("実行環境の短縮ホスト名", short_host)):
        if len(candidate) >= 4 and candidate.lower() not in ALLOWED_ENV_IDENTIFIERS:
            if (label, candidate) not in tokens:
                tokens.append((label, candidate))

    return tokens


def resolve_markdown_targets(targets: Sequence[str]) -> tuple[list[Path], list[str]]:
    """指定パスを検証し、対象Markdown一覧と入力エラー一覧を返却。"""
    collected: list[Path] = []
    errors: list[str] = []
    seen: set[Path] = set()

    for raw in targets:
        target = Path(raw)
        if not target.exists():
            errors.append(f"指定されたパスが存在しません: {raw}")
            continue
        if target.is_dir():
            for root_str, dirnames, filenames in os.walk(target):
                # 依存・管理ディレクトリへの再帰を枝刈り
                dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIR_NAMES)
                root_path = Path(root_str)
                for filename in sorted(filenames):
                    if not filename.lower().endswith(".md"):
                        continue
                    candidate = root_path / filename
                    resolved = candidate.resolve()
                    if resolved not in seen and candidate.is_file():
                        seen.add(resolved)
                        collected.append(candidate)
        elif target.is_file():
            if not target.name.lower().endswith(".md"):
                errors.append(f"Markdown（.md）以外のファイルは検査対象外です: {raw}")
                continue
            resolved = target.resolve()
            if resolved not in seen:
                seen.add(resolved)
                collected.append(target)
        else:
            errors.append(f"検査可能なファイルまたはディレクトリではありません: {raw}")

    return collected, errors


def contains_identifier_token(line: str, token: str) -> bool:
    """英数字の途中一致を避けて識別子混入を判定。"""
    escaped = re.escape(token)
    pattern = rf"(?<![A-Za-z0-9_-]){escaped}(?![A-Za-z0-9_-])"
    return re.search(pattern, line) is not None


def check_personal_paths_and_tokens(
    line: str,
    line_no: int,
    display_path: str,
    sensitive_tokens: Sequence[tuple[str, str]],
) -> list[Finding]:
    """固有ホームパス・fileスキーム・実行環境識別子の混入を検査。"""
    findings: list[Finding] = []

    if "file:///" in line:
        findings.append(
            Finding(
                severity="P0",
                rule="local-file-uri",
                path=display_path,
                line=line_no,
                message="ローカル専用の file:/// リンクが含まれています（相対パスへ置換）",
            )
        )

    matched_home = False
    for pattern in HOME_PATH_PATTERNS:
        for match in pattern.finditer(line):
            username = match.group(1)
            if username.lower() in ALLOWED_USER_PLACEHOLDERS:
                continue
            if username.startswith("<") or username.startswith("$"):
                continue
            matched_home = True
            # CIログ等への情報残存を防ぐため検出した文字列自体は再出力しない
            findings.append(
                Finding(
                    severity="P0",
                    rule="personal-path",
                    path=display_path,
                    line=line_no,
                    message="ユーザー固有のホームパス候補を検出（プレースホルダーまたは ~ へ置換）",
                )
            )
            break
        if matched_home:
            break

    # すでにホームパスとして報告した行は重複警告を抑止
    if not matched_home:
        for label, token in sensitive_tokens:
            if token.startswith("/"):
                hit = token in line
            else:
                hit = contains_identifier_token(line, token)
            if hit:
                findings.append(
                    Finding(
                        severity="P0",
                        rule="runtime-identifier",
                        path=display_path,
                        line=line_no,
                        message=f"{label}と一致する文字列を検出（説明用プレースホルダーへ置換）",
                    )
                )
                break

    return findings


def check_markdown_links(line: str, line_no: int, file_path: Path, display_path: str) -> list[Finding]:
    """コードスパン外のMarkdown相対リンク切れを検査。"""
    findings: list[Finding] = []
    scrubbed = INLINE_CODE_RE.sub("", line)

    for match in MARKDOWN_LINK_RE.finditer(scrubbed):
        raw_target = match.group(2).strip()
        if not raw_target:
            continue
        # タイトル付きリンク `path "title"` からパス部分のみ抽出
        target_url = raw_target.split()[0].strip("<>")
        if target_url.startswith(("#", "http://", "https://", "mailto:", "tel:", "data:", "file://")):
            continue
        if "://" in target_url:
            continue

        rel_part = target_url.split("#", 1)[0].split("?", 1)[0]
        if not rel_part:
            continue

        resolved = (file_path.parent / rel_part).resolve()
        if not resolved.exists():
            findings.append(
                Finding(
                    severity="P1",
                    rule="broken-link",
                    path=display_path,
                    line=line_no,
                    message=f"リンク先が存在しません: {target_url}",
                )
            )

    return findings


def check_code_comment_ending(line: str, line_no: int, fence_lang: str, display_path: str) -> list[Finding]:
    """コードブロック内の日本語コメント文末が体言止め規約に沿うか検査。"""
    if fence_lang not in HASH_COMMENT_LANGS:
        return []

    stripped = line.strip()
    if not stripped.startswith("#") or stripped.startswith("#!"):
        return []

    comment_body = stripped.lstrip("#").strip()
    if not comment_body or not HIRAGANA_KATAKANA_KANJI_RE.search(comment_body):
        return []

    if BAD_COMMENT_ENDING_RE.search(comment_body):
        return [
            Finding(
                severity="P1",
                rule="code-comment-ending",
                path=display_path,
                line=line_no,
                message=f"コード内コメント文末の規約違反候補（体言止めに統一）: `{stripped}`",
            )
        ]
    if comment_body.endswith(("。", "．")):
        return [
            Finding(
                severity="P2",
                rule="code-comment-period",
                path=display_path,
                line=line_no,
                message=f"コード内コメント末尾に句点あり（句点なしの簡潔表現を推奨）: `{stripped}`",
            )
        ]
    return []


def normalize_visible_text(line: str) -> str:
    """文字数と文末判定のためリンクURLや装飾記号を表示文字列へ正規化。"""
    text = MARKDOWN_LINK_RE.sub(r"\1", line)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    return text.strip()


def classify_sentence_ending(sentence: str) -> str | None:
    """文末の終止カテゴリを判定。"""
    cleaned = sentence.strip()
    for label, pattern in ENDING_PATTERNS:
        if pattern.search(cleaned):
            return label
    return None


def is_prose_candidate(stripped: str) -> bool:
    """地の文としてリズム・文長を検査する対象行か判定。"""
    if not stripped:
        return False
    if stripped.startswith(("#", "|", ">", "<!--", "---", "***", "```", "~~~")):
        return False
    return True


def scan_file(
    file_path: Path,
    sensitive_tokens: Sequence[tuple[str, str]],
    max_sentence_chars: int = DEFAULT_MAX_SENTENCE_CHARS,
) -> list[Finding]:
    """単一Markdownファイルを走査して機械検出項目を返却。"""
    display_path = file_path.as_posix()
    text = file_path.read_text(encoding="utf-8")
    lines = text.splitlines()

    findings: list[Finding] = []
    in_fence = False
    fence_marker = ""
    fence_lang = ""

    # 段落内の連続文末トラッキング
    streak_category: str | None = None
    streak_count = 0
    streak_reported = False

    for index, line in enumerate(lines, start=1):
        stripped = line.strip()

        # コードフェンスの開始・終了判定
        fence_match = re.match(r"^(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)", stripped)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_marker = marker[0] * len(marker)
                fence_lang = fence_match.group(2).lower()
            elif stripped.startswith(fence_marker):
                in_fence = False
                fence_marker = ""
                fence_lang = ""
            streak_category = None
            streak_count = 0
            streak_reported = False
            continue

        findings.extend(check_personal_paths_and_tokens(line, index, display_path, sensitive_tokens))

        if in_fence:
            findings.extend(check_code_comment_ending(line, index, fence_lang, display_path))
            continue

        findings.extend(check_markdown_links(line, index, file_path, display_path))

        if not is_prose_candidate(stripped):
            streak_category = None
            streak_count = 0
            streak_reported = False
            continue

        # 箇条書き記号を除いた本文で文長と文末連続を検査
        body = re.sub(r"^(?:[-*+]|\d+\.)\s+", "", stripped)
        visible = normalize_visible_text(body)

        # 箇条書き行は項目ごとに独立するため、段落の文末連続カウントを区切る
        is_list_item = body != stripped
        if is_list_item:
            streak_category = None
            streak_count = 0
            streak_reported = False

        sentences = SENTENCE_SPLIT_RE.findall(visible)
        if not sentences and len(visible) > max_sentence_chars:
            findings.append(
                Finding(
                    severity="P2",
                    rule="long-sentence",
                    path=display_path,
                    line=index,
                    message=f"1行が長めです（{len(visible)}文字 > {max_sentence_chars}文字）: 文分割または箇条書き化を検討",
                )
            )

        for sentence in sentences:
            trimmed = sentence.strip()
            if len(trimmed) > max_sentence_chars:
                findings.append(
                    Finding(
                        severity="P2",
                        rule="long-sentence",
                        path=display_path,
                        line=index,
                        message=f"1文が長めです（{len(trimmed)}文字 > {max_sentence_chars}文字）: 複数文への分割または箇条書き化を検討",
                    )
                )

            if is_list_item:
                continue

            category = classify_sentence_ending(trimmed)
            if category is not None and category == streak_category:
                streak_count += 1
                if streak_count >= MONOTONOUS_STREAK_LIMIT and not streak_reported:
                    findings.append(
                        Finding(
                            severity="P2",
                            rule="monotonous-endings",
                            path=display_path,
                            line=index,
                            message=f"同一文末（{category}）が{streak_count}文連続しています: 体言止め・文接続・箇条書き化でリズム調整を検討",
                        )
                    )
                    streak_reported = True
            else:
                streak_category = category
                streak_count = 1 if category is not None else 0
                streak_reported = False

    return findings


def parse_fail_severities(raw: str | None) -> set[str]:
    """--fail-on 引数を重大度セットへ変換。"""
    if not raw:
        return set()
    parsed = {part.strip().upper() for part in raw.split(",") if part.strip()}
    invalid = parsed - VALID_SEVERITIES
    if invalid:
        valid_str = ", ".join(sorted(VALID_SEVERITIES))
        invalid_str = ", ".join(sorted(invalid))
        raise ValueError(f"--fail-on に不正な重大度が含まれています: {invalid_str}（有効値: {valid_str}）")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    """CLI引数パーサーを構築。"""
    parser = argparse.ArgumentParser(
        description="日本語Markdown文書（*.md）の固有パス・リンク切れ・コメント文末・長文候補を機械抽出"
    )
    parser.add_argument("targets", nargs="+", help="検査対象のMarkdownファイルまたはディレクトリ")
    parser.add_argument(
        "--max-sentence-chars",
        type=int,
        default=DEFAULT_MAX_SENTENCE_CHARS,
        help=f"長文候補として通知する1文の文字数上限（既定: {DEFAULT_MAX_SENTENCE_CHARS}）",
    )
    parser.add_argument(
        "--fail-on",
        help="指定した重大度（カンマ区切り、例: P0,P1）の検出時に終了コード1を返却",
    )
    parser.add_argument("--json", action="store_true", help="JSON形式で結果を出力")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI実行エントリポイント。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        fail_severities = parse_fail_severities(args.fail_on)
    except ValueError as error:
        parser.error(str(error))

    files, input_errors = resolve_markdown_targets(args.targets)
    if input_errors:
        for message in input_errors:
            print(message, file=sys.stderr)
        return 2
    if not files:
        print("検査対象のMarkdownファイルが見つかりません。", file=sys.stderr)
        return 2

    sensitive_tokens = runtime_sensitive_tokens()
    all_findings: list[Finding] = []
    for md_file in files:
        try:
            all_findings.extend(
                scan_file(
                    md_file,
                    sensitive_tokens=sensitive_tokens,
                    max_sentence_chars=args.max_sentence_chars,
                )
            )
        except (OSError, UnicodeDecodeError) as error:
            print(f"ファイルを読み取れません ({md_file.as_posix()}): {error}", file=sys.stderr)
            return 2

    exit_code = 1 if any(item.severity in fail_severities for item in all_findings) else 0

    if args.json:
        payload = {
            "scanned_files": [f.as_posix() for f in files],
            "finding_count": len(all_findings),
            "findings": [asdict(item) for item in all_findings],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return exit_code

    print(f"Scanned {len(files)} file(s).")
    if not all_findings:
        print("No mechanical issues found.")
        return 0

    severity_order = {"P0": 0, "P1": 1, "P2": 2}
    ordered = sorted(all_findings, key=lambda f: (severity_order.get(f.severity, 9), f.path, f.line))
    for item in ordered:
        print(f"[{item.severity}] {item.path}:{item.line} ({item.rule}) {item.message}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
