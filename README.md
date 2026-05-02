# Subtitle UTF-8 Converter

A small Python tool that recursively scans a directory of Korean subtitle
files (`.smi`, `.srt`), auto-detects each file's encoding, and rewrites
it as UTF-8. Originally built to clean up a Synology NAS subtitle
collection that had accumulated cp949, euc-kr, utf-16-le, and cp1252
files over many years.

The tool:

- detects encoding via BOM, strict UTF-8, then a score-based comparison
  of cp949 / euc-kr / cp1252;
- writes atomically (`tempfile` + `os.replace`) and keeps a `.bak`
  backup of every original;
- inspects SMI / SRT syntax and applies a small set of safe auto-fixes
  (millisecond padding, missing blank lines, charset meta tag, missing
  `<BODY>` tag, the empty `<SYNC Start=>` produced by smisrt.com);
- emits a Markdown report (`result_YYYYMMDD.md`) summarising every file
  it touched, with a separate section for items that need manual review.

> **Note on language.** Console output, status labels, and the report
> are intentionally Korean since this tool targets Korean subtitle
> collections. Code, comments, and this README are in English.

## Requirements

- Python **3.10+** (uses `from __future__ import annotations`,
  `argparse.BooleanOptionalAction`, and `X | None` typing).
- No third-party dependencies — only the Python standard library.

## Installation

```bash
git clone https://github.com/jamongx/subtitle-utf8-converter.git
cd subtitle-utf8-converter
cp .env.example .env
# edit .env and set VIDEO_DIR to your subtitle root directory
```

For Synology NAS deployment with the SynoCommunity Python 3.12 package,
copy the three files (`convert_smi_to_utf8.py`, `run.sh`, `.env`) into
`/volume2/video/scripts/utf8/` and run:

```bash
./run.sh --dry-run
```

## Configuration (`.env`)

| Variable      | Default         | Description                                                  |
|---------------|-----------------|--------------------------------------------------------------|
| `VIDEO_DIR`   | `temp`          | Root directory to scan recursively.                          |
| `EXTENSIONS`  | `.smi,.srt`     | Comma-separated list of file extensions to process.          |
| `BACKUP`      | `true`          | Whether to keep a `.bak` copy of each modified file.         |
| `REPORT_NAME` | _(empty)_       | Custom report filename. Empty = `result_YYYYMMDD.md`.        |

CLI arguments always take precedence over `.env` values.

## Usage

```bash
# Preview what would change (no files written)
python convert_smi_to_utf8.py --dry-run

# Convert files in the directory configured via .env
python convert_smi_to_utf8.py

# Override the target directory
python convert_smi_to_utf8.py /path/to/subtitles

# Disable backups for a single run
python convert_smi_to_utf8.py --no-backup

# Add another extension
python convert_smi_to_utf8.py --ext .smi,.srt,.ass

# Custom report filename
python convert_smi_to_utf8.py --report my-conversion.md
```

The wrapper `run.sh` is a thin convenience layer for Synology NAS:

```bash
./run.sh --dry-run
PYTHON=/path/to/python3.12 ./run.sh   # override the interpreter
```

## How it works

### Encoding detection

1. **BOM** — UTF-8/16/32 byte-order marks are detected first and
   trusted unconditionally.
2. **Strict UTF-8** — files without a BOM are tried as UTF-8 next.
3. **Scored fallback** — for the remaining files, every candidate
   in `FAST_CANDIDATES` (`cp949`, `euc-kr`, `cp1252`) that decodes
   without raising `UnicodeDecodeError` is scored:
   - cp949 / euc-kr: `2.0 × Hangul + 1.0 × ASCII − bad_chars`
   - cp1252 / latin-1 family: `1.0 × (ASCII + Latin extended) − 0.5 × Hangul − bad_chars`
   - Bad characters: U+FFFD (×3), control chars (×2), private-use (×2)
   - Highest-scoring candidate wins; if its score ≤ 0.3 the result is
     flagged as low confidence.
4. **Failure** — if no candidate decodes cleanly, the file is reported
   as `실패 (인코딩 감지 실패)` rather than silently mojibaked.

### Auto-fixes (recorded in `notes`)

| Format | Fix                                                                     |
|--------|-------------------------------------------------------------------------|
| SRT    | Decimal point → comma in timestamps (`00:00:01.5` → `00:00:01,500`)     |
| SRT    | Pad milliseconds to 3 digits                                            |
| SRT    | Insert blank lines between cues when only the separator is missing      |
| SMI    | Update `charset=...` meta tag to `utf-8`                                |
| SMI    | Insert `<BODY>` after `</HEAD>` when only the opening tag is missing    |
| SMI    | Replace `<SYNC Start=>` with `<SYNC Start=0>` (smisrt.com tool pattern) |

### Manual-review warnings (recorded in `warnings`)

- SRT cue with `start > end`, or overlap of 1 s or more with the previous cue
- Possible mojibake (high ratio of replacement / control characters)
- SMI file missing `<SAMI>`, `<BODY>`, or any `<SYNC>` cue
- Empty `<SYNC Start=>` from an unknown source (no signature match)

## Safety

- Every change is written atomically — partial writes never replace
  the original.
- A `.bak` copy is kept by default. `find <root> -name '*.bak' -delete`
  removes them once you have verified playback.
- Synology system folders (`@eaDir`, `#recycle`) and dotfiles are
  excluded from the walk; symlinks are not followed.
- Directory permission errors are reported on stderr; the batch
  continues with the next directory rather than aborting.

## Limitations

- Tuned for Korean subtitle collections. Japanese / Chinese encodings
  (shift_jis, gb18030, big5) are intentionally not in the candidate
  list — see commit history for the rationale.
- Format auto-fixes are intentionally conservative. Anything ambiguous
  is reported as a warning instead of being modified.
- The `.env` parser is intentionally tiny and only handles `KEY=VALUE`,
  full-line `#` comments, and matching quote pairs.

## License

MIT — see `LICENSE` for details.
