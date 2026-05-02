#!/usr/bin/env python3
"""Auto-detect encoding of SMI/SRT subtitle files and convert them to UTF-8.

Usage:
    python convert_smi_to_utf8.py [DIRECTORY] [--no-backup|--backup] [--dry-run]
                                   [--ext .smi,.srt] [--report FILENAME]

Default directory is ./temp; default extensions are .smi and .srt.
Originals are backed up as .bak before overwriting; a markdown report
named result_YYYYMMDD.md is written to the target directory.
Defaults can be configured via a .env file in the same directory as
this script (CLI arguments always take precedence).

NOTE: Console output, status labels, and report text are intentionally
kept in Korean since this tool targets Korean subtitle collections.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path

# Directories to skip during recursive walk: Synology system folders, hidden, etc.
SKIP_DIRS = {"@eaDir", "#recycle", "@SynoFinder-recycle", ".AppleDouble", ".DS_Store"}


class ConversionStatus(Enum):
    CONVERTED = "변환"
    FORMAT_FIXED = "포맷교정"
    DRY_RUN = "드라이런"
    SKIPPED = "건너뜀"
    FAILED = "실패"


class Confidence(Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass
class DetectionResult:
    text: str
    encoding: str
    confidence: Confidence


@dataclass
class ConversionResult:
    path: Path
    status: ConversionStatus
    message: str
    source_encoding: str | None = None
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def format(self) -> str:
        warn = f"  [⚠ {len(self.warnings)}]" if self.warnings else ""
        return f"[{self.status.value:<6}] {self.message}: {self.path}{warn}"


class EncodingDetector:
    """Encoding detector tailored for Korean subtitle files.

    Detection priority:
        1. BOM (UTF-8 / UTF-16 / UTF-32)
        2. Strict UTF-8 decoding
        3. Score-based comparison among Korean candidates (cp949, euc-kr)
           plus cp1252 for English subtitles with Western special chars
        4. Returns None if every candidate fails (no silent fallback)
    """

    BOM_MAP: tuple[tuple[bytes, str], ...] = (
        (b"\xef\xbb\xbf", "utf-8-sig"),
        (b"\xff\xfe\x00\x00", "utf-32-le"),
        (b"\x00\x00\xfe\xff", "utf-32-be"),
        (b"\xff\xfe", "utf-16-le"),
        (b"\xfe\xff", "utf-16-be"),
    )
    # Minimal candidate list for Korean subtitle collections.
    # Japanese / Chinese subtitles are intentionally not supported here.
    FAST_CANDIDATES: tuple[str, ...] = (
        "cp949",   # Korean (most common)
        "euc-kr",  # Subset of cp949
        "cp1252",  # Windows-1252 — English subs with chars like é, '
    )

    def detect(self, data: bytes) -> DetectionResult | None:
        if not data:
            return DetectionResult("", "ascii", Confidence.HIGH)

        for bom, enc in self.BOM_MAP:
            if data.startswith(bom):
                try:
                    text = data.decode(enc).lstrip("\ufeff")
                    return DetectionResult(text, enc, Confidence.HIGH)
                except UnicodeDecodeError:
                    continue

        try:
            return DetectionResult(data.decode("utf-8"), "utf-8", Confidence.HIGH)
        except UnicodeDecodeError:
            pass

        scored: list[tuple[float, str, str]] = []
        for enc in self.FAST_CANDIDATES:
            try:
                text = data.decode(enc).lstrip("\ufeff")
            except (UnicodeDecodeError, LookupError):
                continue
            scored.append((self._score_candidate(text, enc), text, enc))

        if scored:
            scored.sort(key=lambda x: x[0], reverse=True)
            score, text, enc = scored[0]
            if score > 0.7:
                conf = Confidence.HIGH
            elif score > 0.3:
                conf = Confidence.MEDIUM
            else:
                conf = Confidence.LOW
            return DetectionResult(text, enc, conf)

        return None

    @staticmethod
    def _score_candidate(text: str, encoding: str) -> float:
        """Score how natural the decoded text looks for Korean / Western subs."""
        if not text:
            return 0.0

        n = len(text)
        korean = ascii_p = latin_p = bad = 0
        for c in text:
            cp = ord(c)
            if 0xAC00 <= cp <= 0xD7A3:           # Hangul syllables
                korean += 1
            elif 0x20 <= cp <= 0x7E or c in "\n\r\t":
                ascii_p += 1
            elif 0xA0 <= cp <= 0x017F:           # Latin-1 Supplement + Latin Extended-A
                latin_p += 1
            elif cp == 0xFFFD:
                bad += 3
            elif cp < 0x20:
                bad += 2
            elif 0xE000 <= cp <= 0xF8FF:         # Private use — usually mojibake
                bad += 2

        enc = encoding.lower().replace("_", "-")

        if enc in {"cp1252", "windows-1252", "iso-8859-1", "iso-8859-15", "latin-1"}:
            # Western: ASCII + Latin extended is natural.
            # Hangul appearing here means the file should have decoded as cp949.
            korean_penalty = korean * 0.5
            return max(0.0, (ascii_p + latin_p - bad - korean_penalty) / n)

        # cp949 / euc-kr (or others): Hangul abundance is the natural signal.
        return max(0.0, (korean * 2.0 + ascii_p - bad) / n)


class FormatNormalizer:
    """Normalize charset meta tags to UTF-8 (with or without quotes)."""

    _CHARSET_RE = re.compile(
        r"(charset\s*=\s*)([\"']?)([A-Za-z0-9_\-]+)\2",
        re.IGNORECASE,
    )
    _UTF8_NAMES = {"utf-8", "utf8"}

    def normalize(self, text: str) -> tuple[str, list[str]]:
        notes: list[str] = []

        def replace(match: re.Match[str]) -> str:
            quote = match.group(2)
            current = match.group(3)
            if current.lower() in self._UTF8_NAMES:
                return match.group(0)
            notes.append(f"charset={current} → utf-8")
            return f"{match.group(1)}{quote}utf-8{quote}"

        new_text = self._CHARSET_RE.sub(replace, text)
        return new_text, notes


class SyntaxFixer:
    """Inspect SMI/SRT syntax; auto-fix only safe cases, warn on the rest."""

    _SRT_TIMING_RE = re.compile(
        r"^(\s*)(\d{1,2}:\d{2}:\d{2})([.,])(\d{1,3})\s*-->\s*"
        r"(\d{1,2}:\d{2}:\d{2})([.,])(\d{1,3})(\s*)$",
        re.MULTILINE,
    )
    _CUE_NUMBER_RE = re.compile(r"^\s*\d+\s*$")
    _CUE_TIMING_LINE_RE = re.compile(
        r"^\s*\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}\s*-->\s*"
        r"\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}\s*$"
    )
    _SRT_TIMING_PARSE_RE = re.compile(
        r"(\d{1,2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*"
        r"(\d{1,2}):(\d{2}):(\d{2}),(\d{3})"
    )

    def fix(self, text: str, suffix: str) -> tuple[str, list[str], list[str]]:
        suffix = suffix.lower()
        if suffix == ".srt":
            return self._fix_srt(text)
        if suffix == ".smi":
            return self._fix_smi(text)
        return text, [], []

    def _fix_srt(self, text: str) -> tuple[str, list[str], list[str]]:
        notes: list[str] = []
        warnings: list[str] = []

        dot_count = 0
        pad_count = 0

        def normalize_timing(m: re.Match[str]) -> str:
            nonlocal dot_count, pad_count
            ms1_orig, ms2_orig = m.group(4), m.group(7)
            if m.group(3) == "." or m.group(6) == ".":
                dot_count += 1
            if len(ms1_orig) < 3 or len(ms2_orig) < 3:
                pad_count += 1
            ms1 = ms1_orig.ljust(3, "0")
            ms2 = ms2_orig.ljust(3, "0")
            return (
                f"{m.group(1)}{m.group(2)},{ms1} --> "
                f"{m.group(5)},{ms2}{m.group(8)}"
            )

        text = self._SRT_TIMING_RE.sub(normalize_timing, text)
        if dot_count:
            notes.append(f"SRT 타임스탬프 점→콤마 ({dot_count}개)")
        if pad_count:
            notes.append(f"SRT 밀리초 3자리 보정 ({pad_count}개)")

        text, blank_count = self._insert_missing_blanks(text)
        if blank_count:
            notes.append(f"큐 사이 빈 줄 추가 ({blank_count}개)")

        # Sub-second overlaps are a normal part of subtitle authoring
        # (smooth speaker transitions), so they are ignored. Only warn
        # when overlap is at least 1 second — matches the "1초 이상" message.
        overlap_warn_threshold_ms = 1000
        prev_end_ms = -1
        bad_internal = 0
        out_of_order = 0
        for m in self._SRT_TIMING_PARSE_RE.finditer(text):
            start_ms = self._to_ms(*m.group(1, 2, 3, 4))
            end_ms = self._to_ms(*m.group(5, 6, 7, 8))
            if start_ms > end_ms:
                bad_internal += 1
            if 0 <= prev_end_ms and (prev_end_ms - start_ms) >= overlap_warn_threshold_ms:
                out_of_order += 1
            prev_end_ms = end_ms

        if bad_internal:
            warnings.append(f"종료시간이 시작시간보다 빠른 큐 {bad_internal}개")
        if out_of_order:
            warnings.append(f"1초 이상 겹치거나 역순인 큐 {out_of_order}개")
        if self._mojibake_likely(text):
            warnings.append("문자 깨짐 의심 (모지바케 가능성)")

        return text, notes, warnings

    # Matches every empty-Start variant: `<SYNC Start=>`, `<SYNC Start="">`,
    # `<SYNC Start='' >`, etc. Group 1 captures up to and including `=`;
    # the optional empty quotes / whitespace are consumed; `>` is preserved
    # via lookahead so the substitution can simply append `0`.
    _SMI_EMPTY_START_RE = re.compile(
        r"(<SYNC\b[^>]*?\bStart\s*=\s*)(?:\"\s*\"|'\s*'|)\s*(?=>)",
        re.IGNORECASE,
    )
    _SMI_KNOWN_TOOL_SIGNATURES = (
        re.compile(r"smisrt\.com", re.IGNORECASE),
        re.compile(r"subtitles\s+convert\s+tool", re.IGNORECASE),
    )
    # Restrict signature detection to the header area to avoid false
    # positives caused by the same string appearing in subtitle body text.
    _SMI_SIGNATURE_SCAN_BYTES = 2048

    def _fix_smi(self, text: str) -> tuple[str, list[str], list[str]]:
        notes: list[str] = []
        warnings: list[str] = []

        if not re.search(r"<SAMI\b", text, re.IGNORECASE):
            warnings.append("<SAMI> 루트 태그 누락")

        # Auto-insert missing `<BODY>` opening tag when `</HEAD>` and
        # `</BODY>` are present — closing tags signal the author intended
        # a BODY region, so insertion is safe.
        text, body_inserted = self._insert_missing_body_open(text)
        if body_inserted:
            notes.append("<BODY> 여는 태그 자동 삽입 (</HEAD> 직후)")
        elif not re.search(r"<BODY\b", text, re.IGNORECASE):
            warnings.append("<BODY> 태그 누락")

        # Empty SYNC Start handling: when a known tool signature
        # (e.g. smisrt.com) is present in the header area, fix it
        # automatically (Start=0). Otherwise, only warn — we cannot
        # safely guess the author's intent for unknown sources.
        header = text[: self._SMI_SIGNATURE_SCAN_BYTES]
        is_known_tool = any(sig.search(header) for sig in self._SMI_KNOWN_TOOL_SIGNATURES)
        if is_known_tool:
            text, fix_count = self._SMI_EMPTY_START_RE.subn(r"\g<1>0", text)
            if fix_count:
                notes.append(
                    f"빈 SYNC Start={fix_count}개 → Start=0 (smisrt.com 도구 패턴 자동 교정)"
                )
        else:
            empty_count = len(self._SMI_EMPTY_START_RE.findall(text))
            if empty_count:
                warnings.append(f"SYNC Start 속성 비어있음 ({empty_count}개)")

        if not re.search(r"<SYNC\b", text, re.IGNORECASE):
            warnings.append("SYNC 큐가 하나도 없음")

        if self._mojibake_likely(text):
            warnings.append("문자 깨짐 의심 (모지바케 가능성)")

        return text, notes, warnings

    def _insert_missing_body_open(self, text: str) -> tuple[str, bool]:
        """Insert `<BODY>` right after `</HEAD>` when only the opening tag is missing.

        All conditions must hold:
            - `<BODY>` opening tag absent
            - `</HEAD>` present (gives a precise insertion point)
            - `</BODY>` present (strong signal the author intended a BODY region)
        """
        if re.search(r"<BODY\b", text, re.IGNORECASE):
            return text, False
        if not re.search(r"</BODY>", text, re.IGNORECASE):
            return text, False
        if not re.search(r"</HEAD>", text, re.IGNORECASE):
            return text, False

        line_ending = "\r\n" if "\r\n" in text else "\n"
        new_text, count = re.subn(
            r"(</HEAD>)",
            lambda m: f"{m.group(1)}{line_ending}<BODY>",
            text,
            count=1,
            flags=re.IGNORECASE,
        )
        return new_text, count > 0

    def _insert_missing_blanks(self, text: str) -> tuple[str, int]:
        """Insert blank lines between SRT cues when only the separator is missing.

        To avoid mistaking an in-text number for a cue start, the heuristic
        recognises a cue start only when a number-only line is immediately
        followed by a valid timing line.
        """
        line_ending = "\r\n" if "\r\n" in text else "\n"
        lines = text.split(line_ending)
        out: list[str] = []
        fixes = 0
        for i, line in enumerate(lines):
            is_cue_start = (
                self._CUE_NUMBER_RE.match(line)
                and i + 1 < len(lines)
                and self._CUE_TIMING_LINE_RE.match(lines[i + 1])
            )
            if is_cue_start and out and out[-1].strip() != "":
                out.append("")
                fixes += 1
            out.append(line)
        if fixes:
            return line_ending.join(out), fixes
        return text, 0

    @staticmethod
    def _to_ms(h: str, m: str, s: str, ms: str) -> int:
        return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms)

    @staticmethod
    def _mojibake_likely(text: str) -> bool:
        if not text:
            return False
        bad = sum(
            1
            for c in text
            if c == "\ufffd" or (ord(c) < 32 and c not in "\n\r\t")
        )
        return (bad / len(text)) > 0.02


class SubtitleConverter:
    """Convert one subtitle file to UTF-8 atomically and apply syntax fixes."""

    UTF8_ALIASES = {"utf-8", "utf-8-sig", "ascii"}

    def __init__(
        self,
        detector: EncodingDetector | None = None,
        normalizer: FormatNormalizer | None = None,
        syntax_fixer: SyntaxFixer | None = None,
        *,
        backup: bool = True,
        dry_run: bool = False,
    ) -> None:
        self.detector = detector or EncodingDetector()
        self.normalizer = normalizer or FormatNormalizer()
        self.syntax_fixer = syntax_fixer or SyntaxFixer()
        self.backup = backup
        self.dry_run = dry_run

    def convert(self, path: Path) -> ConversionResult:
        try:
            data = path.read_bytes()
        except OSError as exc:
            return ConversionResult(path, ConversionStatus.FAILED, f"읽기 실패 ({exc})")

        detected = self.detector.detect(data)
        if detected is None:
            return ConversionResult(path, ConversionStatus.FAILED, "인코딩 감지 실패")

        text = detected.text
        source_enc = detected.encoding
        normalized_enc = source_enc.lower().replace("_", "-")
        encoding_change = normalized_enc not in self.UTF8_ALIASES

        text, charset_notes = self.normalizer.normalize(text)
        text, syntax_notes, syntax_warnings = self.syntax_fixer.fix(text, path.suffix)

        warnings: list[str] = list(syntax_warnings)
        if detected.confidence is Confidence.MEDIUM:
            warnings.append(f"인코딩 감지 신뢰도 보통 ({source_enc})")
        elif detected.confidence is Confidence.LOW:
            warnings.append(f"인코딩 감지 신뢰도 낮음 — 결과 검토 필요 ({source_enc})")

        format_notes = charset_notes + syntax_notes
        format_change = bool(format_notes)

        if not encoding_change and not format_change:
            return ConversionResult(
                path,
                ConversionStatus.SKIPPED,
                f"이미 {source_enc}",
                source_enc,
                warnings=warnings,
            )

        message_parts: list[str] = []
        all_notes: list[str] = []
        if encoding_change:
            label = f"{source_enc} → utf-8"
            message_parts.append(label)
            all_notes.append(f"인코딩 변환 ({label})")
        message_parts.extend(format_notes)
        all_notes.extend(format_notes)
        message = ", ".join(message_parts)

        if self.dry_run:
            return ConversionResult(
                path, ConversionStatus.DRY_RUN, message, source_enc, all_notes, warnings
            )

        try:
            if self.backup:
                self._make_backup(path, data)
            self._atomic_write(path, text)
        except OSError as exc:
            return ConversionResult(path, ConversionStatus.FAILED, f"쓰기 실패 ({exc})")

        status = (
            ConversionStatus.CONVERTED if encoding_change else ConversionStatus.FORMAT_FIXED
        )
        return ConversionResult(path, status, message, source_enc, all_notes, warnings)

    @staticmethod
    def _make_backup(path: Path, data: bytes) -> None:
        backup_path = path.with_suffix(path.suffix + ".bak")
        if not backup_path.exists():
            backup_path.write_bytes(data)

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        """Write atomically via tempfile + os.replace; clean up tmp on failure."""
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            os.replace(tmp_path, path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise


class BatchConverter:
    """Walk a directory recursively and apply SubtitleConverter to each file.

    System folders such as Synology's @eaDir / #recycle and dotfiles are
    skipped; symlinks are not followed; directory access errors are
    reported on stderr and the walk continues.
    """

    def __init__(
        self,
        root: Path,
        extensions: set[str],
        converter: SubtitleConverter,
    ) -> None:
        self.root = root
        self.extensions = {e.lower() for e in extensions}
        self.converter = converter

    def discover(self) -> list[Path]:
        found: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(
            self.root, followlinks=False, onerror=self._on_walk_error
        ):
            dirnames[:] = [
                d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
            ]
            for fname in filenames:
                if Path(fname).suffix.lower() in self.extensions:
                    found.append(Path(dirpath) / fname)
        return sorted(found)

    @staticmethod
    def _on_walk_error(exc: OSError) -> None:
        print(f"⚠ 디렉토리 접근 실패: {exc}", file=sys.stderr)

    def run(self) -> list[ConversionResult]:
        files = self.discover()
        if not files:
            print(f"변환할 파일이 없습니다 ({self.root}, 확장자={sorted(self.extensions)})")
            return []

        results: list[ConversionResult] = []
        for path in files:
            result = self.converter.convert(path)
            print(result.format())
            results.append(result)
        return results

    @staticmethod
    def summarize(results: list[ConversionResult]) -> dict[ConversionStatus, int]:
        counts = {status: 0 for status in ConversionStatus}
        for r in results:
            counts[r.status] += 1
        return counts


class ReportWriter:
    """Write the conversion summary as a Markdown report."""

    SECTION_ORDER: tuple[ConversionStatus, ...] = (
        ConversionStatus.CONVERTED,
        ConversionStatus.FORMAT_FIXED,
        ConversionStatus.DRY_RUN,
        ConversionStatus.SKIPPED,
        ConversionStatus.FAILED,
    )
    SECTION_TITLES: dict[ConversionStatus, str] = {
        ConversionStatus.CONVERTED: "변환 성공",
        ConversionStatus.FORMAT_FIXED: "포맷 교정",
        ConversionStatus.DRY_RUN: "드라이런 (변환 예정)",
        ConversionStatus.SKIPPED: "이미 UTF-8 (건너뜀)",
        ConversionStatus.FAILED: "실패",
    }

    def write(
        self,
        results: list[ConversionResult],
        root: Path,
        output: Path,
        *,
        dry_run: bool,
    ) -> None:
        counts = BatchConverter.summarize(results)
        warned = [r for r in results if r.warnings]
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        mode = "dry-run (실제 변환 없음)" if dry_run else "실제 변환"

        lines: list[str] = [
            "# 자막 변환 결과",
            "",
            f"- **실행 시각:** {timestamp}",
            f"- **대상 디렉토리:** `{root}`",
            f"- **모드:** {mode}",
            f"- **총 파일 수:** {len(results)}",
            f"- **경고 발생 파일:** {len(warned)}",
            "",
            "## 요약",
            "",
            "| 상태 | 개수 |",
            "|------|------|",
        ]
        for status in self.SECTION_ORDER:
            count = counts[status]
            if count:
                lines.append(f"| {self.SECTION_TITLES[status]} | {count} |")
        if warned:
            lines.append(f"| ⚠️ 경고 (자동 교정 안됨) | {len(warned)} |")
        lines.append("")

        grouped: dict[ConversionStatus, list[ConversionResult]] = {
            s: [] for s in ConversionStatus
        }
        for r in results:
            grouped[r.status].append(r)

        for status in self.SECTION_ORDER:
            items = grouped[status]
            if not items:
                continue
            lines.append(f"## {self.SECTION_TITLES[status]} ({len(items)})")
            lines.append("")
            for r in items:
                rel = self._safe_relative(r.path, root)
                detail = f" — {r.message}" if r.message else ""
                lines.append(f"- `{rel}`{detail}")
            lines.append("")

        if warned:
            lines.append(f"## ⚠️ 주의 필요 ({len(warned)})")
            lines.append("")
            lines.append("자동 교정이 위험하거나 신뢰도가 낮은 항목입니다. 수동 확인 권장.")
            lines.append("")
            for r in warned:
                rel = self._safe_relative(r.path, root)
                lines.append(f"- `{rel}` *(상태: {r.status.value})*")
                for w in r.warnings:
                    lines.append(f"  - {w}")
            lines.append("")

        output.write_text("\n".join(lines), encoding="utf-8")

    @staticmethod
    def _safe_relative(path: Path, root: Path) -> str:
        try:
            return str(path.relative_to(root))
        except ValueError:
            return f"<outside-root>/{path.name}"


def load_env_file(path: Path) -> dict[str, str]:
    """Tiny .env parser. KEY=VALUE form, '#' comments at line start, trims quotes."""
    if not path.exists():
        return {}
    config: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            config[key] = value
    return config


def _env_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() not in {"false", "0", "no", "off", ""}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    env = load_env_file(Path(__file__).resolve().parent / ".env")
    default_dir = env.get("VIDEO_DIR") or "temp"
    default_ext = env.get("EXTENSIONS") or ".smi,.srt"
    default_backup = _env_bool(env.get("BACKUP"), True)
    default_report = env.get("REPORT_NAME") or None

    parser = argparse.ArgumentParser(description="SMI/SRT 자막을 UTF-8로 변환")
    parser.add_argument(
        "directory",
        nargs="?",
        default=default_dir,
        help=f"대상 디렉토리 (.env 또는 기본: {default_dir})",
    )
    parser.add_argument(
        "--backup",
        action=argparse.BooleanOptionalAction,
        default=default_backup,
        help="원본 .bak 백업 생성 여부 (--backup / --no-backup)",
    )
    parser.add_argument("--dry-run", action="store_true", help="실제 변환 없이 대상 파일만 출력")
    parser.add_argument(
        "--ext",
        default=default_ext,
        help=f"처리할 확장자 (.env 또는 기본: {default_ext})",
    )
    parser.add_argument(
        "--report",
        default=default_report,
        help="결과 마크다운 파일명 (기본: result_YYYYMMDD.md)",
    )
    parser.add_argument("--no-report", action="store_true", help="결과 리포트 생성 안 함")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    root = Path(args.directory).resolve()
    if not root.exists():
        print(f"디렉토리를 찾을 수 없습니다: {root}", file=sys.stderr)
        return 1

    extensions = {e.strip() for e in args.ext.split(",") if e.strip()}
    converter = SubtitleConverter(backup=args.backup, dry_run=args.dry_run)
    batch = BatchConverter(root=root, extensions=extensions, converter=converter)

    results = batch.run()
    if not results:
        return 0

    counts = BatchConverter.summarize(results)
    warned = sum(1 for r in results if r.warnings)
    print(
        f"\n총 {len(results)}개 | "
        f"변환 {counts[ConversionStatus.CONVERTED]} | "
        f"포맷교정 {counts[ConversionStatus.FORMAT_FIXED]} | "
        f"드라이런 {counts[ConversionStatus.DRY_RUN]} | "
        f"건너뜀 {counts[ConversionStatus.SKIPPED]} | "
        f"실패 {counts[ConversionStatus.FAILED]} | "
        f"경고 {warned}"
    )

    if not args.no_report:
        report_name = args.report or f"result_{datetime.now().strftime('%Y%m%d')}.md"
        report_path = root / report_name
        try:
            ReportWriter().write(results, root, report_path, dry_run=args.dry_run)
            print(f"\n리포트 저장: {report_path}")
        except OSError as exc:
            print(f"\n리포트 저장 실패: {exc}", file=sys.stderr)

    return 0 if counts[ConversionStatus.FAILED] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
