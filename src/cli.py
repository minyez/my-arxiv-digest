#!/usr/bin/env python3
"""Collect arXiv submissions and revisions, rank them, and e-mail a daily digest."""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import html as html_mod
import json
import locale
import os
import plistlib
import random
import re
import shutil
import smtplib
import ssl
import subprocess
import sys
import textwrap
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo

# --------------------------------------------------------------------------- constants

ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV = "{http://arxiv.org/schemas/atom}"
OPENSEARCH = "{http://a9.com/-/spec/opensearch/1.1/}"
ARXIV_API = "https://export.arxiv.org/api/query"
ARXIV_RSS = "https://rss.arxiv.org/rss/{category}"
ARXIV_AUTHOR_URL = "https://arxiv.org/a/{author_id}.html"
USER_AGENT = "my-arxiv-digest/1.0 (personal research digest; Python stdlib)"

CLI_PATH = Path(__file__).resolve()
EXAMPLE_CONFIG = CLI_PATH.with_name("config.example.toml")
DEFAULT_CONFIG = Path("~/.config/my-arxiv-digest/config.toml").expanduser()
DEFAULT_STATE_DIR = Path("~/.local/state/my-arxiv-digest").expanduser()
DEFAULT_OUTPUT_DIR = Path("~/.local/share/my-arxiv-digest/issues").expanduser()

LABEL = "com.minyez.arxiv-digest"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ARXIV_ID_RE = re.compile(r"/abs/([^/?#]+)$")
VERSION_RE = re.compile(r"v(\d+)$")


class DigestError(RuntimeError):
    """A user-facing error; the CLI prints it without a traceback."""


# --------------------------------------------------------------------------- small utilities


def log(message: str) -> None:
    """Write a timestamped progress line to stderr."""
    stamp = dt.datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", file=sys.stderr)


def clean_text(value: str | None) -> str:
    """Collapse all whitespace, including newlines, to single spaces."""
    return re.sub(r"\s+", " ", value or "").strip()


def atomic_write_text(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def write_json(path: Path, data) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DigestError(f"cannot read {path}: {exc}") from exc


GREEK = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ",
    "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ",
    "pi": "π", "varpi": "ϖ", "rho": "ρ", "varrho": "ϱ", "sigma": "σ",
    "varsigma": "ς", "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "ϕ",
    "chi": "χ", "psi": "ψ", "omega": "ω", "Gamma": "Γ", "Delta": "Δ",
    "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ",
    "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
}
MATH_SYMBOLS = {
    r"\hbar": "ℏ", r"\ell": "ℓ", r"\partial": "∂", r"\nabla": "∇",
    r"\infty": "∞", r"\pm": "±", r"\mp": "∓", r"\times": "×",
    r"\cdot": "·", r"\approx": "≈", r"\sim": "∼", r"\simeq": "≃",
    r"\to": "→", r"\rightarrow": "→", r"\leftarrow": "←",
    r"\ge": "≥", r"\geq": "≥", r"\le": "≤", r"\leq": "≤",
    r"\neq": "≠", r"\equiv": "≡", r"\langle": "⟨", r"\rangle": "⟩",
    r"\sum": "Σ", r"\int": "∫", r"\prod": "∏", r"\sqrt": "√",
    r"\ldots": "…", r"\dots": "…", r"\cdots": "⋯", r"\%": "%",
    r"\_": "_", r"\&": "&", r"\#": "#", r"\,": " ", r"\;": " ",
    r"\:": " ", r"\!": "", r"\ ": " ", r"\left": "", r"\right": "",
}


def latex_to_text(text: str) -> str:
    """Turn common inline LaTeX from arXiv metadata into readable plain text."""
    if not text:
        return ""
    value = str(text)
    value = re.sub(r"\$\$(.+?)\$\$", r"\1", value, flags=re.S)
    value = re.sub(r"\$(.+?)\$", r"\1", value, flags=re.S)
    value = re.sub(r"\\\((.+?)\\\)", r"\1", value, flags=re.S)
    format_commands = (
        "mathrm|mathbf|mathit|mathcal|text|textrm|boldsymbol|operatorname|"
        "textit|textbf|emph"
    )
    for _ in range(4):
        value = re.sub(
            rf"\\(?:{format_commands})\s*\{{([^{{}}]*)\}}",
            r"\1", value,
        )
    value = re.sub(rf"\\(?:{format_commands})(?![A-Za-z])\s*", "", value)
    value = re.sub(r"\\sqrt\s*\{([^{}]*)\}", r"√(\1)", value)
    value = re.sub(r"\\frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r"(\1)/(\2)", value)
    for command in sorted(MATH_SYMBOLS, key=len, reverse=True):
        value = re.sub(re.escape(command) + r"(?![A-Za-z])", MATH_SYMBOLS[command], value)
    for command, symbol in GREEK.items():
        value = re.sub(rf"\\{command}(?![A-Za-z])", symbol, value)
    value = re.sub(r"\{([^{}]*)\}", r"\1", value)
    value = re.sub(r"\\([A-Za-z]+)", r"\1", value)
    value = value.replace("$", "")
    value = re.sub(r"[ \t]+", " ", value)
    return value.strip()


def html_escape(value) -> str:
    return html_mod.escape(str(value or ""), quote=True)


def md_escape(value) -> str:
    return clean_text(str(value or "")).replace("|", "\\|")


def truncate(text: str, limit: int) -> str:
    """Trim at a sentence boundary when one is reasonably close to the limit."""
    text = clean_text(text)
    if len(text) <= limit:
        return text
    cut = text[:limit]
    best = -1
    for marker in (". ", "? ", "! ", "。", "；"):
        idx = cut.rfind(marker)
        if idx > best:
            best = idx
    if best >= int(limit * 0.55):
        return cut[: best + 1].rstrip() + " …"
    return cut.rstrip() + " …"


def parse_iso_datetime(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def parse_hhmm(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", value or "")
    if not match:
        raise DigestError(f"invalid time {value!r}; expected HH:MM")
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise DigestError(f"invalid time {value!r}; expected HH:MM")
    return hour, minute


# --------------------------------------------------------------------------- configuration


def system_language() -> str:
    """Use the primary interface language, including in a launchd job without LANG."""
    language = ""
    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["/usr/bin/defaults", "read", "-g", "AppleLanguages"],
                capture_output=True, text=True, timeout=2, check=True,
            )
            first = re.match(r'\s*\(\s*"?([\w-]+)', result.stdout)
            if first:
                language = first.group(1)
        except (OSError, subprocess.SubprocessError):
            pass
    if not language:
        for key in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
            language = os.environ.get(key, "").split(":", 1)[0].strip()
            if language:
                break
    if not language:
        try:
            language = locale.getlocale(getattr(locale, "LC_MESSAGES", locale.LC_CTYPE))[0] or ""
        except (ValueError, locale.Error):
            return "zh"
    code = re.split(r"[-_.@]", language, maxsplit=1)[0].lower()
    return "en" if code in ("en", "english") else "zh"


def default_config() -> dict:
    return {
        "digest": {
            "timezone": "Asia/Shanghai",
            "language": "auto",
            "window_hours": 36,
            "announce_hour": 10,
            "max_papers": 15,
            "max_per_topic": 5,
            "max_candidates": 100,
            "min_score": 3,
            "send_empty": False,
            "output_dir": str(DEFAULT_OUTPUT_DIR),
            "state_dir": str(DEFAULT_STATE_DIR),
        },
        "arxiv": {
            "categories": [
                "cond-mat.mtrl-sci",
                "cond-mat.str-el",
                "cond-mat.mes-hall",
                "cond-mat.supr-con",
                "physics.comp-ph",
                "physics.chem-ph",
            ],
            "max_results": 1000,
            "page_size": 200,
            "request_delay": 3.0,
        },
        "email": {
            "enabled": True,
            "host": "in-v3.mailjet.com",
            "port": 587,
            "starttls": True,
            "ssl": False,
            "from": "arXiv Digest <digest@example.org>",
            "to": [],
            "username_env": "MAILJET_API_KEY",
            "password_env": "MAILJET_SECRET_KEY",
            "env_file": "~/.config/my-arxiv-digest/env",
            "keychain_service": "my-arxiv-digest",
            "subject_prefix": "arXiv 日报",
        },
        "schedule": {"time": "10:00"},
        "follow": {
            "file": "~/.config/my-arxiv-digest/authors.txt",
            "topic_name": "关注作者",
            "description": "关注作者的新论文；不要求关键词命中，优先展示。",
            "min_score": 5.0,
            "max_per_topic": 5,
            "author_cache_days": 1,
        },
        "watch_authors": [],
        "topics": [],
    }


def _deep_merge(base: dict, override: dict) -> dict:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def config_path_from(path: str | None) -> Path:
    return Path(path or os.environ.get("ARXIV_DIGEST_CONFIG") or DEFAULT_CONFIG).expanduser()


def unique_names(names: list[str]) -> list[str]:
    """Deduplicate author names case-insensitively, preserving the first spelling."""
    seen: set[str] = set()
    result: list[str] = []
    for name in names:
        name = clean_text(name)
        key = name.casefold()
        if name and key not in seen:
            seen.add(key)
            result.append(name)
    return result


def read_authors_file(path: Path) -> list[str]:
    """Read raw author-rule lines; blank lines and ``#`` comments are ignored."""
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise DigestError(f"cannot read authors file {path}: {exc}") from exc
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def write_authors_file(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        "# my-arxiv-digest followed authors.\n"
        "# Format: Name | category=... | coauthor=... | arxiv_author=...\n"
        "# Use: arxiv-digest authors add \"Name | category=cond-mat.mtrl-sci\"\n"
        + "".join(f"{line.strip()}\n" for line in lines if line.strip())
    )
    atomic_write_text(path, content, mode=0o600)


def parse_author_rule(line: str, source: str = "file") -> dict:
    """Parse ``Name | key=value | ...`` into an author rule.

    Keys: category/categories, coauthor/coauthors, exclude_coauthor(s),
    arxiv_author.  Values may be comma-separated where a list is useful.
    """
    raw = clean_text(line)
    if not raw:
        raise DigestError("empty author rule")
    parts = [part.strip() for part in raw.split("|")]
    name = parts[0]
    if not name:
        raise DigestError(f"author rule has no name: {line!r}")
    rule = {
        "name": name,
        "line": raw,
        "source": source,
        "categories": [],
        "coauthors": [],
        "exclude_coauthors": [],
        "arxiv_author": None,
        "arxiv_ids": [],
        "arxiv_ok": False,
    }
    for part in parts[1:]:
        if not part:
            continue
        if "=" not in part:
            raise DigestError(f"author rule item must be key=value: {part!r} in {line!r}")
        key, value = part.split("=", 1)
        key = key.strip().lower().replace("-", "_")
        value = value.strip()
        values = [item.strip() for item in value.split(",") if item.strip()]
        if key in ("category", "categories"):
            rule["categories"].extend(values)
        elif key in ("coauthor", "coauthors"):
            rule["coauthors"].extend(values)
        elif key in ("exclude_coauthor", "exclude_coauthors"):
            rule["exclude_coauthors"].extend(values)
        elif key == "arxiv_author":
            if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
                raise DigestError(f"invalid arXiv author ID {value!r} in {line!r}")
            rule["arxiv_author"] = value
        else:
            raise DigestError(f"unknown author rule key {key!r} in {line!r}")
    rule["categories"] = unique_names(rule["categories"])
    rule["coauthors"] = unique_names(rule["coauthors"])
    rule["exclude_coauthors"] = unique_names(rule["exclude_coauthors"])
    return rule


def load_config(path: str | None = None) -> tuple[dict, Path]:
    config_path = config_path_from(path)
    if not config_path.exists():
        raise DigestError(
            f"config not found: {config_path}\n"
            "Run: arxiv-digest init"
        )
    try:
        with config_path.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise DigestError(f"cannot parse {config_path}: {exc}") from exc

    cfg = _deep_merge(default_config(), raw)
    cfg["_config_path"] = str(config_path)

    digest = cfg["digest"]
    digest["window_hours"] = int(digest["window_hours"])
    digest["announce_hour"] = int(digest["announce_hour"])
    digest["max_papers"] = int(digest["max_papers"])
    digest["max_per_topic"] = int(digest["max_per_topic"])
    digest["max_candidates"] = int(digest["max_candidates"])
    digest["min_score"] = float(digest["min_score"])
    digest["output_dir"] = str(Path(digest["output_dir"]).expanduser())
    digest["state_dir"] = str(Path(digest["state_dir"]).expanduser())
    if digest["language"] == "auto":
        digest["language"] = system_language()
    elif digest["language"] not in ("zh", "en"):
        raise DigestError("digest.language must be 'auto', 'zh' or 'en'")
    if not 1 <= digest["window_hours"] <= 24 * 14:
        raise DigestError("digest.window_hours must be between 1 and 336")

    arxiv = cfg["arxiv"]
    if not isinstance(arxiv["categories"], list) or not arxiv["categories"]:
        raise DigestError("arxiv.categories must be a non-empty list")
    arxiv["categories"] = [str(c).strip() for c in arxiv["categories"] if str(c).strip()]
    arxiv["page_size"] = max(1, min(int(arxiv["page_size"]), 1000))
    arxiv["max_results"] = max(1, int(arxiv["max_results"]))

    email = cfg["email"]
    if isinstance(email.get("to"), str):
        email["to"] = [item.strip() for item in email["to"].split(",") if item.strip()]
    email["to"] = [str(item).strip() for item in email.get("to") or [] if str(item).strip()]
    email["port"] = int(email["port"])
    email["env_file"] = str(Path(email["env_file"]).expanduser())

    topics = cfg.get("topics") or []
    if not topics:
        raise DigestError("no topics configured; add at least one [[topics]] block")
    names = set()
    for topic in topics:
        if not isinstance(topic, dict):
            raise DigestError("each [[topics]] entry must be a table")
        name = clean_text(topic.get("name"))
        if not name:
            raise DigestError("each topic needs a name")
        if name in names:
            raise DigestError(f"duplicate topic name: {name}")
        names.add(name)
        topic["name"] = name
        keywords = topic.get("keywords") or []
        if isinstance(keywords, str):
            keywords = [keywords]
        topic["keywords"] = [clean_text(k) for k in keywords if clean_text(k)]
        if not topic["keywords"]:
            raise DigestError(f"topic {name!r} has no keywords")
        topic["exclude"] = [clean_text(x) for x in topic.get("exclude") or [] if clean_text(x)]
        topic["authors"] = [clean_text(x) for x in topic.get("authors") or [] if clean_text(x)]
        topic["categories"] = [clean_text(x) for x in topic.get("categories") or [] if clean_text(x)]
        topic["weight"] = float(topic.get("weight", 1.0))
        if "min_score" in topic:
            topic["min_score"] = float(topic["min_score"])
        if "max_per_topic" in topic:
            topic["max_per_topic"] = int(topic["max_per_topic"])
        topic["order"] = len(names)

    follow = cfg["follow"]
    follow["file"] = str(Path(follow["file"]).expanduser())
    follow["topic_name"] = clean_text(follow.get("topic_name")) or "关注作者"
    follow["description"] = clean_text(follow.get("description"))
    follow["min_score"] = float(follow.get("min_score", 5.0))
    follow["max_per_topic"] = int(follow.get("max_per_topic", 5))
    follow["author_cache_days"] = int(follow.get("author_cache_days", 1))
    if follow["topic_name"] in names:
        raise DigestError("follow.topic_name must not collide with a [[topics]] name")

    cfg["watch_authors"] = unique_names(cfg.get("watch_authors") or [])
    file_lines = read_authors_file(Path(follow["file"]))
    rules = [parse_author_rule(line, "file") for line in file_lines]
    rules += [parse_author_rule(name, "config") for name in cfg["watch_authors"]]
    cfg["author_rules"] = rules
    cfg["followed_authors"] = unique_names([rule["name"] for rule in rules])
    return cfg, config_path


def ensure_dirs(cfg: dict) -> None:
    Path(cfg["digest"]["output_dir"]).mkdir(parents=True, exist_ok=True)
    Path(cfg["digest"]["state_dir"]).mkdir(parents=True, exist_ok=True)
    Path(cfg["digest"]["state_dir"], "logs").mkdir(parents=True, exist_ok=True)


def issue_directory(cfg: dict, date: str) -> Path:
    if not DATE_RE.match(date):
        raise DigestError(f"invalid date {date!r}; expected YYYY-MM-DD")
    return Path(cfg["digest"]["output_dir"]) / date


def latest_issue_date(cfg: dict) -> str | None:
    root = Path(cfg["digest"]["output_dir"])
    if not root.exists():
        return None
    dates = sorted(p.name for p in root.iterdir() if p.is_dir() and DATE_RE.match(p.name))
    return dates[-1] if dates else None


# --------------------------------------------------------------------------- issue window


def resolve_window(
    cfg: dict,
    date: str | None = None,
    hours: int | None = None,
    now: dt.datetime | None = None,
) -> tuple[str, dt.datetime, dt.datetime]:
    """Return (issue_date, start_utc, end_utc).

    For an explicit date, the window ends at ``announce_hour`` local time on
    that date (clamped to now).  Without a date, it ends now and the issue label
    rolls back before the announcement hour, because the newest listing then is
    the previous one.
    """
    tz = ZoneInfo(cfg["digest"]["timezone"])
    current = now or dt.datetime.now(dt.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    current = current.astimezone(dt.timezone.utc)
    announce_hour = int(cfg["digest"]["announce_hour"])
    window = int(hours or cfg["digest"]["window_hours"])

    if date:
        try:
            day = dt.date.fromisoformat(date)
        except ValueError as exc:
            raise DigestError(f"invalid date {date!r}; expected YYYY-MM-DD") from exc
        end_local = dt.datetime.combine(day, dt.time(announce_hour, 0), tzinfo=tz)
        end = min(end_local.astimezone(dt.timezone.utc), current)
        issue_date = day.isoformat()
    else:
        local = current.astimezone(tz)
        issue_day = local.date()
        if local.hour < announce_hour:
            issue_day -= dt.timedelta(days=1)
        issue_date = issue_day.isoformat()
        end = current

    start = end - dt.timedelta(hours=window)
    return issue_date, start, end


# --------------------------------------------------------------------------- state


class StateStore:
    def __init__(self, root: Path):
        self.root = root
        self.seen_path = root / "seen.json"
        self.last_run_path = root / "last_run.json"

    def load_seen(self) -> dict:
        data = read_json(self.seen_path, {"version": 1, "seen": {}})
        if not isinstance(data, dict) or not isinstance(data.get("seen"), dict):
            return {"version": 1, "seen": {}}
        return data

    def is_seen(self, arxiv_id: str) -> bool:
        return arxiv_id in self.load_seen()["seen"]

    def mark_seen(self, papers: list[dict], issue_date: str) -> None:
        data = self.load_seen()
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        for paper in papers:
            data["seen"][paper["id"]] = {
                "date": issue_date,
                "title": paper.get("title", ""),
                "version": paper.get("version"),
                "updated": paper.get("updated"),
                "marked_at": now,
            }
        data["version"] = 1
        data["updated"] = now
        write_json(self.seen_path, data)

    def last_run(self) -> dict | None:
        return read_json(self.last_run_path, None)

    def record_run(self, status: str, **fields) -> None:
        payload = {
            "status": status,
            "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            **fields,
        }
        write_json(self.last_run_path, payload)


# --------------------------------------------------------------------------- arXiv client


def parse_author_page_ids(page: str) -> list[str]:
    """Extract arXiv IDs from an author page (``/a/<id>.html``)."""
    ids: list[str] = []
    for raw in re.findall(r'href="(?:https?://arxiv\.org)?/abs/([^"#?]+)"', page):
        arxiv_id = re.sub(r"v\d+$", "", raw.strip())
        if arxiv_id and arxiv_id not in ids:
            ids.append(arxiv_id)
    return ids


def resolve_author_rules(cfg: dict, state: "StateStore") -> None:
    """Attach arXiv author-page paper IDs to rules that specify ``arxiv_author``.

    Results are cached for ``follow.author_cache_days``.  A failed fetch keeps
    the rule on its name+filters fallback; it never aborts the digest.
    """
    rules = [rule for rule in cfg.get("author_rules", []) if rule.get("arxiv_author")]
    if not rules:
        return
    cache_path = state.root / "author_pages.json"
    cache = read_json(cache_path, {"version": 1, "authors": {}})
    if not isinstance(cache, dict) or not isinstance(cache.get("authors"), dict):
        cache = {"version": 1, "authors": {}}
    ttl_days = max(0, int(cfg["follow"].get("author_cache_days", 1)))
    now = dt.datetime.now(dt.timezone.utc)
    changed = False

    for rule in rules:
        author_id = rule["arxiv_author"]
        entry = cache["authors"].get(author_id)
        fetched_at = parse_iso_datetime(entry.get("fetched_at")) if entry else None
        fresh = bool(
            entry and fetched_at and (now - fetched_at).total_seconds() < ttl_days * 86400
        )
        if not fresh:
            try:
                raw = _http_get(
                    ARXIV_AUTHOR_URL.format(author_id=author_id),
                    {},
                    timeout=45,
                    retries=2,
                    accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                )
                ids = parse_author_page_ids(raw.decode("utf-8", "replace"))
                entry = {
                    "ids": ids,
                    "ok": True,
                    "fetched_at": now.isoformat(timespec="seconds"),
                    "name": rule["name"],
                }
                log(f"author page {author_id} ({rule['name']}): {len(ids)} papers")
            except Exception as exc:  # network/parse failure: keep the fallback
                previous = (entry or {}).get("ids", [])
                entry = {
                    "ids": previous,
                    "ok": False,
                    "fetched_at": now.isoformat(timespec="seconds"),
                    "name": rule["name"],
                    "error": str(exc)[:300],
                }
                log(f"author page {author_id} ({rule['name']}) failed: {exc}")
            cache["authors"][author_id] = entry
            changed = True
        rule["arxiv_ids"] = list(entry.get("ids") or [])
        rule["arxiv_ok"] = bool(entry.get("ok"))

    if changed:
        cache["version"] = 1
        write_json(cache_path, cache)


def _http_get(
    url: str,
    params: dict,
    timeout: int = 90,
    retries: int = 5,
    accept: str = "application/atom+xml, application/xml;q=0.9, */*;q=0.8",
) -> bytes:
    query = urllib.parse.urlencode(params)
    full = f"{url}?{query}"
    last_error: Exception | None = None
    for attempt in range(retries):
        request = urllib.request.Request(
            full,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": accept,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code not in (429, 500, 502, 503, 504):
                body = exc.read().decode("utf-8", "replace")[:300]
                raise DigestError(f"arXiv API HTTP {exc.code}: {body}") from exc
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            delay = int(retry_after) if retry_after and retry_after.isdigit() else min(90, 8 * 2**attempt)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            delay = min(90, 8 * 2**attempt)
        if attempt == retries - 1:
            break
        delay += random.uniform(0, 2)
        log(f"arXiv request failed ({last_error}); retrying in {delay:.0f}s")
        time.sleep(delay)
    raise DigestError(f"arXiv API unavailable after {retries} attempts: {last_error}")


def parse_arxiv_entry(entry: ET.Element) -> dict | None:
    id_text = clean_text(entry.findtext(f"{ATOM}id"))
    match = ARXIV_ID_RE.search(id_text)
    if not match:
        return None
    token = match.group(1)
    version_match = VERSION_RE.search(token)
    version = token[version_match.start() :] if version_match else None
    arxiv_id = token[: version_match.start()] if version_match else token

    published_raw = (entry.findtext(f"{ATOM}published") or "").strip()
    updated_raw = (entry.findtext(f"{ATOM}updated") or "").strip()
    published = parse_iso_datetime(published_raw)
    updated = parse_iso_datetime(updated_raw)
    if published is None:
        return None

    primary = entry.find(f"{ARXIV}primary_category")
    categories = [c.get("term") for c in entry.findall(f"{ATOM}category") if c.get("term")]
    primary_category = primary.get("term") if primary is not None else (categories[0] if categories else None)

    return {
        "id": arxiv_id,
        "version": version,
        "title": clean_text(entry.findtext(f"{ATOM}title")),
        "abstract": clean_text(entry.findtext(f"{ATOM}summary")),
        "authors": [clean_text(a.findtext(f"{ATOM}name")) for a in entry.findall(f"{ATOM}author")],
        "categories": categories,
        "primary_category": primary_category,
        "published": published_raw,
        "updated": updated_raw,
        "published_ts": published.timestamp(),
        "updated_ts": updated.timestamp() if updated else published.timestamp(),
        "comment": clean_text(entry.findtext(f"{ARXIV}comment")),
        "journal_ref": clean_text(entry.findtext(f"{ARXIV}journal_ref")),
        "doi": clean_text(entry.findtext(f"{ARXIV}doi")),
        "links": {
            "abs": f"https://arxiv.org/abs/{arxiv_id}",
            "pdf": f"https://arxiv.org/pdf/{arxiv_id}",
            "html": f"https://arxiv.org/html/{arxiv_id}",
        },
        "sources": ["arxiv"],
    }


def fetch_arxiv(cfg: dict, start: dt.datetime, end: dt.datetime) -> tuple[list[dict], dict]:
    categories = list(dict.fromkeys(cfg["arxiv"]["categories"]))
    search = "(" + " OR ".join(f"cat:{category}" for category in categories) + ")"
    search += f" AND submittedDate:[{start:%Y%m%d%H%M} TO {end:%Y%m%d%H%M}]"

    page_size = int(cfg["arxiv"]["page_size"])
    max_results = int(cfg["arxiv"]["max_results"])
    delay = float(cfg["arxiv"]["request_delay"])
    offset = 0
    total_available: int | None = None
    pages = 0
    papers: dict[str, dict] = {}

    while True:
        limit = min(page_size, max_results - offset)
        if limit <= 0:
            break
        params = {
            "search_query": search,
            "start": offset,
            "max_results": limit,
            "sortBy": "submittedDate",
            "sortOrder": "ascending",
        }
        raw = _http_get(ARXIV_API, params)
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            raise DigestError(f"arXiv returned malformed XML: {exc}") from exc

        if total_available is None:
            total_available = int(root.findtext(f"{OPENSEARCH}totalResults") or 0)
            log(f"arXiv reports {total_available} submissions in window; fetching up to {max_results}")

        entries = root.findall(f"{ATOM}entry")
        if not entries and offset < min(total_available or 0, max_results):
            time.sleep(5)
            raw = _http_get(ARXIV_API, params)
            root = ET.fromstring(raw)
            entries = root.findall(f"{ATOM}entry")
            if not entries:
                log(f"arXiv returned an empty page at offset {offset}; stopping")
                break

        pages += 1
        for entry in entries:
            paper = parse_arxiv_entry(entry)
            if paper is None:
                continue
            published = parse_iso_datetime(paper["published"])
            if published is None or not (start <= published <= end):
                continue  # a replacement of an older paper, not a new submission
            existing = papers.get(paper["id"])
            if existing:
                existing["categories"] = list(dict.fromkeys(existing["categories"] + paper["categories"]))
                continue
            papers[paper["id"]] = paper

        offset += len(entries)
        target = min(total_available or 0, max_results)
        log(f"arXiv: {len(papers)} unique papers from {offset}/{target}")
        if offset >= target or not entries:
            break
        time.sleep(delay)

    result = sorted(papers.values(), key=lambda p: (p["published_ts"], p["id"]))
    stats = {
        "query": search,
        "total_available": total_available or 0,
        "fetched": len(result),
        "pages": pages,
        "truncated": bool(total_available and total_available > max_results),
    }
    return result, stats


def fetch_arxiv_by_ids(ids: list[str]) -> list[dict]:
    """Fetch current metadata for known arXiv IDs, including version/updated."""
    papers: dict[str, dict] = {}
    for offset in range(0, len(ids), 50):
        batch = ids[offset : offset + 50]
        raw = _http_get(
            ARXIV_API,
            {"id_list": ",".join(batch), "max_results": len(batch)},
        )
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            raise DigestError(f"arXiv returned malformed XML: {exc}") from exc
        for entry in root.findall(f"{ATOM}entry"):
            paper = parse_arxiv_entry(entry)
            if paper:
                papers[paper["id"]] = paper
    return list(papers.values())


def fetch_revisions(cfg: dict) -> tuple[list[dict], dict]:
    """Return replacements announced in the current arXiv RSS listing.

    The Atom API's ``submittedDate`` filter does not return replacements of
    older papers.  arXiv's per-category RSS feed is the daily announcement
    listing and carries ``announce_type`` values ``new``, ``cross``,
    ``replace``, and ``replace-cross``.
    """
    categories = list(dict.fromkeys(cfg["arxiv"]["categories"]))
    replacements: dict[str, set[str]] = {}
    errors: list[str] = []
    for category in categories:
        url = ARXIV_RSS.format(category=category)
        try:
            raw = _http_get(
                url,
                {},
                accept="application/rss+xml, application/xml;q=0.9, */*;q=0.8",
            )
            root = ET.fromstring(raw)
        except (DigestError, ET.ParseError) as exc:
            errors.append(f"{category}: {exc}")
            log(f"arXiv RSS {category} failed: {exc}")
            continue

        for item in root.findall("./channel/item"):
            announce = clean_text(item.findtext(f"{ARXIV}announce_type")).lower()
            if announce not in ("replace", "replace-cross"):
                continue
            match = ARXIV_ID_RE.search(clean_text(item.findtext("link")))
            if not match:
                continue
            token = match.group(1)
            version_match = VERSION_RE.search(token)
            arxiv_id = token[: version_match.start()] if version_match else token
            replacements.setdefault(arxiv_id, set()).add(announce)

    if not replacements:
        return [], {"revisions": 0, "revision_errors": errors}

    try:
        papers = fetch_arxiv_by_ids(sorted(replacements))
    except DigestError as exc:
        errors.append(f"id_list: {exc}")
        log(f"arXiv revision metadata failed: {exc}")
        return [], {"revisions": 0, "revision_errors": errors}
    for paper in papers:
        paper["revised"] = True
        paper["announce_type"] = "+".join(sorted(replacements.get(paper["id"], [])))
        paper["revised_date"] = (paper.get("updated") or "")[:10]
    return papers, {"revisions": len(papers), "revision_errors": errors}


def _rss_datetime(value: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(clean_text(value), "%a, %d %b %Y %H:%M:%S %z")
    except (TypeError, ValueError):
        return None


def fetch_rss_papers(cfg: dict) -> tuple[list[dict], dict]:
    """Build a candidate list from the current per-category RSS listing.

    This is the fallback when the Atom API refuses access.  RSS has no
    separate first-submission timestamp, so ``pubDate`` is used for both
    display and ordering; ``announce_type`` still identifies revisions.
    """
    categories = list(dict.fromkeys(cfg["arxiv"]["categories"]))
    papers: dict[str, dict] = {}
    errors: list[str] = []
    for category in categories:
        url = ARXIV_RSS.format(category=category)
        try:
            raw = _http_get(
                url,
                {},
                accept="application/rss+xml, application/xml;q=0.9, */*;q=0.8",
            )
            root = ET.fromstring(raw)
        except (DigestError, ET.ParseError) as exc:
            errors.append(f"{category}: {exc}")
            log(f"arXiv RSS {category} failed: {exc}")
            continue

        for item in root.findall("./channel/item"):
            announce = clean_text(item.findtext(f"{ARXIV}announce_type")).lower()
            match = ARXIV_ID_RE.search(clean_text(item.findtext("link")))
            if not match:
                continue
            token = match.group(1)
            guid = clean_text(item.findtext("guid"))
            if guid:
                guid_token = guid.rsplit(":", 1)[-1]
                if VERSION_RE.search(guid_token):
                    token = guid_token
            version_match = VERSION_RE.search(token)
            arxiv_id = token[: version_match.start()] if version_match else token
            version = token[version_match.start() :] if version_match else None
            item_categories = [
                clean_text(category_node.text)
                for category_node in item.findall("category")
                if clean_text(category_node.text)
            ]
            if arxiv_id in papers:
                existing = papers[arxiv_id]
                existing["categories"] = list(dict.fromkeys(existing["categories"] + item_categories))
                if announce == "new":
                    existing["announce_type"] = "new"
                    existing["revised"] = False
                elif announce in ("replace", "replace-cross"):
                    existing["announce_type"] = announce
                    existing["revised"] = True
                continue

            title = clean_text(item.findtext("title"))
            description = clean_text(item.findtext("description"))
            abstract = (
                description.split("Abstract:", 1)[1].strip()
                if "Abstract:" in description
                else description
            )
            creator = clean_text(item.findtext("{http://purl.org/dc/elements/1.1/}creator"))
            authors = [part.strip() for part in creator.split(",") if part.strip()]
            pub_dt = _rss_datetime(item.findtext("pubDate"))
            published = pub_dt.isoformat() if pub_dt else ""
            papers[arxiv_id] = {
                "id": arxiv_id,
                "version": version,
                "title": title,
                "abstract": abstract,
                "authors": authors,
                "categories": item_categories,
                "primary_category": item_categories[0] if item_categories else None,
                "published": published,
                "updated": published,
                "published_ts": pub_dt.timestamp() if pub_dt else 0.0,
                "updated_ts": pub_dt.timestamp() if pub_dt else 0.0,
                "comment": "",
                "journal_ref": "",
                "doi": "",
                "links": {
                    "abs": f"https://arxiv.org/abs/{arxiv_id}",
                    "pdf": f"https://arxiv.org/pdf/{arxiv_id}",
                    "html": f"https://arxiv.org/html/{arxiv_id}",
                },
                "announce_type": announce,
                "revised": announce in ("replace", "replace-cross"),
                "sources": ["arxiv-rss"],
            }

    result = list(papers.values())
    revisions = sum(1 for paper in result if paper.get("revised"))
    stats = {
        "query": "rss:" + ",".join(categories),
        "total_available": len(result),
        "fetched": len(result),
        "pages": len(categories),
        "truncated": False,
        "source": "rss",
        "revisions": revisions,
        "revision_errors": errors,
    }
    return result, stats


def merge_revisions(papers: list[dict], revisions: list[dict]) -> list[dict]:
    """Merge replacement records into the new-submission list by base ID."""
    by_id = {paper["id"]: paper for paper in papers}
    for revision in revisions:
        existing = by_id.get(revision["id"])
        if existing is None or revision.get("updated_ts", 0) > existing.get("updated_ts", 0):
            by_id[revision["id"]] = revision
        else:
            existing["revised"] = True
            existing["announce_type"] = revision.get("announce_type")
            existing["revised_date"] = revision.get("revised_date")
    return list(by_id.values())


# --------------------------------------------------------------------------- scoring


def compile_term(term: str) -> tuple[str, re.Pattern]:
    """Compile a keyword into (field, regex).

    Supported prefixes: ``title:``, ``abstract:``, ``re:``.  Plain terms match
    whole words and treat spaces, hyphens, and underscores as interchangeable,
    so ``electron-phonon`` also matches ``electron phonon``.
    """
    raw = clean_text(term)
    field = "both"
    prefix_match = re.match(r"^(title|abstract|re):(.*)$", raw, re.I)
    if prefix_match:
        prefix = prefix_match.group(1).lower()
        body = prefix_match.group(2).strip()
        field = {"title": "title", "abstract": "abstract", "re": "both"}[prefix]
        if prefix == "re":
            if not body:
                raise DigestError(f"empty regular expression in keyword {term!r}")
            try:
                return field, re.compile(body, re.I)
            except re.error as exc:
                raise DigestError(f"bad regular expression {body!r}: {exc}") from exc
        raw = body
    parts = [re.escape(part) for part in re.split(r"[\s\-_]+", raw) if part]
    if not parts:
        raise DigestError(f"empty keyword {term!r}")
    pattern = r"(?<![\w])" + r"[-\s_]+".join(parts) + r"(?![\w])"
    try:
        return field, re.compile(pattern, re.I)
    except re.error as exc:
        raise DigestError(f"bad keyword {term!r}: {exc}") from exc


def _search_term(field: str, regex: re.Pattern, title: str, abstract: str) -> tuple[bool, bool]:
    title_hit = field in ("both", "title") and bool(regex.search(title))
    abstract_hit = field in ("both", "abstract") and bool(regex.search(abstract))
    return title_hit or abstract_hit, title_hit and abstract_hit


def score_paper(paper: dict, topic: dict, cfg: dict) -> dict | None:
    title = paper.get("title", "")
    abstract = paper.get("abstract", "")
    haystack = f"{title} {abstract}"

    for exclusion in topic.get("exclude", []):
        field, regex = compile_term(exclusion)
        target = title if field == "title" else abstract if field == "abstract" else haystack
        if regex.search(target):
            return None

    score = 0.0
    hits: list[str] = []
    for keyword in topic.get("keywords", []):
        field, regex = compile_term(keyword)
        matched, in_both = _search_term(field, regex, title, abstract)
        if not matched:
            continue
        clean_keyword = re.sub(r"^(title|abstract|re):", "", keyword, flags=re.I).strip()
        hits.append(clean_keyword)
        if field == "both":
            score += 4.0 if in_both or regex.search(title) else 1.0
        elif field == "title":
            score += 4.0
        else:
            score += 1.0

    author_text = "; ".join(paper.get("authors", []))
    for author in topic.get("authors", []):
        _, regex = compile_term(author)
        if regex.search(author_text):
            score += 5.0
            hits.append(f"author:{author}")

    explicit_categories = set(topic.get("categories", []))
    if explicit_categories and paper.get("primary_category") in explicit_categories:
        score += 1.0

    score = round(score * float(topic.get("weight", 1.0)), 2)
    threshold = float(topic.get("min_score", cfg["digest"]["min_score"]))
    if score < threshold:
        return None

    deduped_hits = list(dict.fromkeys(hits))
    return {
        "topic": topic["name"],
        "score": score,
        "hits": deduped_hits,
    }


def author_rules_for_scoring(cfg: dict) -> list[dict]:
    """Return configured rules, plus simple rules for legacy followed names."""
    rules = list(cfg.get("author_rules") or [])
    known = {clean_text(rule.get("name")).casefold() for rule in rules}
    for name in cfg.get("followed_authors", []):
        if clean_text(name).casefold() not in known:
            rules.append({
                "name": name,
                "source": "legacy",
                "categories": [],
                "coauthors": [],
                "exclude_coauthors": [],
                "arxiv_author": None,
                "arxiv_ids": [],
                "arxiv_ok": False,
            })
    return rules


def author_rule_filters_match(paper: dict, rule: dict) -> bool:
    """Check category/coauthor constraints; an empty filter list is unrestricted."""
    categories = {str(cat).casefold() for cat in paper.get("categories", [])}
    if paper.get("primary_category"):
        categories.add(str(paper["primary_category"]).casefold())
    if rule.get("categories") and not any(
        category.casefold() in categories for category in rule["categories"]
    ):
        return False

    author_text = "; ".join(paper.get("authors", []))
    for coauthor in rule.get("coauthors", []):
        _, regex = compile_term(coauthor)
        if not regex.search(author_text):
            return False
    for excluded in rule.get("exclude_coauthors", []):
        _, regex = compile_term(excluded)
        if regex.search(author_text):
            return False
    return True


def matched_followed_authors(paper: dict, cfg: dict) -> list[str]:
    """Return followed-author rule names that match this paper.

    If an arXiv author page was fetched successfully, its paper IDs are
    authoritative.  Otherwise the rule falls back to name + optional filters.
    """
    author_text = "; ".join(paper.get("authors", []))
    hits: list[str] = []
    for rule in author_rules_for_scoring(cfg):
        name = clean_text(rule.get("name"))
        if not name:
            continue
        if rule.get("arxiv_author") and rule.get("arxiv_ok"):
            if paper.get("id") in set(rule.get("arxiv_ids") or []):
                hits.append(name)
            continue
        _, regex = compile_term(name)
        if not regex.search(author_text):
            continue
        if not author_rule_filters_match(paper, rule):
            continue
        hits.append(name)
    return unique_names(hits)


def score_papers(papers: list[dict], cfg: dict) -> list[dict]:
    topics = cfg["topics"]
    follow = cfg["follow"]
    follow_topic = follow["topic_name"]
    matched: list[dict] = []
    for paper in papers:
        matches = []
        for topic in topics:
            match = score_paper(paper, topic, cfg)
            if match:
                match["order"] = topic["order"]
                matches.append(match)

        followed = matched_followed_authors(paper, cfg)
        if followed:
            paper["followed"] = True
            paper["followed_authors"] = followed

        if not matches:
            if not followed:
                continue
            matches = [{
                "topic": follow_topic,
                "score": float(follow["min_score"]),
                "hits": [f"author:{name}" for name in followed],
                "order": -1,
            }]

        matches.sort(key=lambda item: (-item["score"], item["order"]))
        paper["topic_matches"] = matches
        paper["best_topic"] = matches[0]["topic"]
        paper["score"] = matches[0]["score"]
        if followed and paper["best_topic"] != follow_topic:
            already_counted = any(
                hit.startswith("author:") for hit in matches[0].get("hits", [])
            )
            if not already_counted:
                paper["score"] = round(paper["score"] + 5.0, 2)
        matched.append(paper)
    return matched


def _rank_key(paper: dict):
    return (
        0 if paper.get("followed") else 1,
        -float(paper.get("score", 0.0)),
        -float(paper.get("published_ts", 0.0)),
        paper.get("id", ""),
    )


def cap_candidates(matched: list[dict], cfg: dict) -> list[dict]:
    """Limit the candidate set while retaining papers from different topics."""
    limit = int(cfg["digest"]["max_candidates"])
    if len(matched) <= limit:
        return sorted(matched, key=_rank_key)
    topics = cfg["topics"]
    per_topic = max(1, limit // max(1, len(topics)))
    keep: set[str] = set()
    for paper in matched:
        if paper.get("followed"):
            keep.add(paper["id"])
    for topic in topics:
        items = [
            paper
            for paper in matched
            if any(match["topic"] == topic["name"] for match in paper["topic_matches"])
        ]
        for paper in sorted(items, key=_rank_key)[:per_topic]:
            keep.add(paper["id"])
    if len(keep) > limit:
        keep = {paper["id"] for paper in sorted(
            (p for p in matched if p["id"] in keep), key=_rank_key
        )[:limit]}
    selected = [paper for paper in matched if paper["id"] in keep]
    selected.sort(key=_rank_key)
    return selected


# --------------------------------------------------------------------------- selection


@cache
def _english_topic_labels() -> dict[str, str]:
    with CLI_PATH.with_name("topics.en.toml").open("rb") as handle:
        return tomllib.load(handle)


def _topic_text(value: str | None, cfg: dict) -> str:
    """Localize stock labels for display, keeping topic IDs stable in saved issues."""
    text = clean_text(value)
    if cfg["digest"]["language"] == "en":
        return _english_topic_labels().get(text, text)
    return text


def _followed_reason(names: list[str], en: bool) -> str:
    if en:
        label = "Followed author" if len(names) == 1 else "Followed authors"
        return f"{label}: " + ", ".join(names)
    return "关注作者：" + "、".join(names)


def _reason(paper: dict, topic: dict, cfg: dict, language: str | None = None) -> str:
    en = (language or cfg["digest"]["language"]) == "en"
    hits = []
    for match in paper.get("topic_matches", []):
        if match["topic"] == topic["name"]:
            hits.extend(match["hits"])
    hits = list(dict.fromkeys(hits))[:4]
    followed = paper.get("followed_authors") or []
    if topic["name"] == cfg["follow"]["topic_name"]:
        names = followed or [hit.split(":", 1)[-1] for hit in hits]
        return _followed_reason(names, en)
    if en:
        match = "Matched: " + ", ".join(hits) if hits else "Topic match"
    else:
        match = "关键词命中：" + "、".join(hits) if hits else "主题相关"
    parts = [match]
    if followed:
        parts.append(_followed_reason(followed[:2], en))
    if paper.get("primary_category"):
        parts.append(("Primary category: " if en else "主分类 ") + paper["primary_category"])
    return (" · " if en else "；").join(parts)


def _selection_entry(paper: dict, topic: dict, cfg: dict) -> dict:
    return {
        "id": paper["id"],
        "topic": topic["name"],
        "reason": _reason(paper, topic, cfg),
        "tldr": "",
    }


def follow_topic_spec(cfg: dict) -> dict:
    return {
        "name": cfg["follow"]["topic_name"],
        "description": cfg["follow"].get("description", ""),
    }


def auto_select(matched: list[dict], cfg: dict) -> list[dict]:
    """Prioritize followed authors, then round-robin across topics."""
    max_total = int(cfg["digest"]["max_papers"])
    follow = cfg["follow"]
    follow_spec = follow_topic_spec(cfg)
    topics_by_name = {topic["name"]: topic for topic in cfg["topics"]}
    selected: list[dict] = []
    selected_ids: set[str] = set()

    followed_items = sorted((paper for paper in matched if paper.get("followed")), key=_rank_key)
    follow_cap = int(follow.get("max_per_topic", 5))
    for paper in followed_items[:follow_cap]:
        if len(selected) >= max_total:
            break
        topic = topics_by_name.get(paper.get("best_topic"), follow_spec)
        selected.append(_selection_entry(paper, topic, cfg))
        selected_ids.add(paper["id"])

    queues: list[tuple[dict, list[dict]]] = []
    for topic in cfg["topics"]:
        items = [
            paper for paper in matched
            if paper.get("best_topic") == topic["name"] and paper["id"] not in selected_ids
        ]
        items.sort(key=_rank_key)
        cap = int(topic.get("max_per_topic", cfg["digest"]["max_per_topic"]))
        queues.append((topic, items[:cap] if cap > 0 else items))

    follow_only = [
        paper for paper in followed_items
        if paper.get("best_topic") == follow["topic_name"] and paper["id"] not in selected_ids
    ]
    if follow_only:
        queues.insert(0, (follow_spec, follow_only[:follow_cap]))

    rank = 0
    while len(selected) < max_total and any(rank < len(items) for _, items in queues):
        for topic, items in queues:
            if rank < len(items) and len(selected) < max_total:
                paper = items[rank]
                if paper["id"] in selected_ids:
                    continue
                selected.append(_selection_entry(paper, topic, cfg))
                selected_ids.add(paper["id"])
        rank += 1
    return selected


def validate_selection(data, matched: list[dict], cfg: dict, source: Path) -> list[dict]:
    by_id = {paper["id"]: paper for paper in matched}
    topics_by_name = {topic["name"]: topic for topic in cfg["topics"]}
    topics_by_name[cfg["follow"]["topic_name"]] = follow_topic_spec(cfg)
    automatic = isinstance(data, dict) and data.get("mode") == "auto"
    other_language = "zh" if cfg["digest"]["language"] == "en" else "en"
    entries = data.get("papers") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise DigestError(f"{source}: expected a 'papers' list")

    unknown: list[str] = []
    seen: set[str] = set()
    result: list[dict] = []
    for item in entries:
        if isinstance(item, str):
            paper_id = item
            item = {}
        elif isinstance(item, dict):
            paper_id = str(item.get("id") or "").strip()
        else:
            raise DigestError(f"{source}: each paper must be an id or object")
        if not paper_id:
            continue
        if paper_id in seen:
            continue
        seen.add(paper_id)
        paper = by_id.get(paper_id)
        if paper is None:
            unknown.append(paper_id)
            continue
        topic_name = clean_text(item.get("topic")) or paper.get("best_topic")
        topic = topics_by_name.get(topic_name)
        if topic is None and topic_name:
            # An edit may use the English heading from a previous candidates.md.
            labels = _english_topic_labels()
            topic = next((t for name, t in topics_by_name.items() if labels.get(name) == topic_name), None)
        if topic is None:
            raise DigestError(f"{source}: unknown topic {topic_name!r}")
        # An automatic selection can contain hand edits. Refresh only generated reasons.
        reason = clean_text(item.get("reason"))
        if not reason or (automatic and reason == _reason(paper, topic, cfg, other_language)):
            reason = _reason(paper, topic, cfg)
        result.append({
            **paper,
            "topic": topic["name"],
            "reason": reason,
            "tldr": clean_text(item.get("tldr")),
        })
    if unknown:
        raise DigestError(
            f"{source}: {len(unknown)} id(s) are not in candidates.json: "
            + ", ".join(unknown[:12])
            + (" …" if len(unknown) > 12 else "")
        )
    return result


def load_or_build_selection(issue_dir: Path, matched: list[dict], cfg: dict) -> list[dict]:
    selected_path = issue_dir / "selected.json"
    if selected_path.exists():
        data = read_json(selected_path, {})
        return validate_selection(data, matched, cfg, selected_path)
    entries = auto_select(matched, cfg)
    write_json(selected_path, {
        "date": issue_dir.name,
        "mode": "auto",
        "papers": entries,
    })
    return validate_selection({"papers": entries}, matched, cfg, selected_path)


# --------------------------------------------------------------------------- rendering


def select_by_topic(selected: list[dict], cfg: dict) -> list[tuple[dict, list[dict]]]:
    groups = []
    follow_items = [
        item for item in selected if item["topic"] == cfg["follow"]["topic_name"]
    ]
    if follow_items:
        groups.append((follow_topic_spec(cfg), follow_items))
    for topic in cfg["topics"]:
        items = [item for item in selected if item["topic"] == topic["name"]]
        if items:
            groups.append((topic, items))
    return groups


def revised_count(selected: list[dict]) -> int:
    return sum(1 for item in selected if item.get("revised"))


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def _digest_title(cfg: dict) -> str:
    return "arXiv Digest" if cfg["digest"]["language"] == "en" else "arXiv 日报"


def _subject_prefix(cfg: dict) -> str:
    prefix = clean_text(cfg["email"].get("subject_prefix"))
    # Earlier versions of init wrote the Chinese default into every configuration.
    return _digest_title(cfg) if not prefix or prefix == "arXiv 日报" else prefix


def build_subject(issue_date: str, selected: list[dict], cfg: dict) -> str:
    prefix = f"{_subject_prefix(cfg)} {issue_date} · "
    revisions = revised_count(selected)
    if cfg["digest"]["language"] == "en":
        if not selected:
            return prefix + "No matching submissions today"
        if revisions:
            return prefix + f"{_count(len(selected), 'matching paper')} ({_count(revisions, 'revision')})"
        return prefix + _count(len(selected), "matching new submission")
    if selected:
        if revisions:
            return prefix + f"{len(selected)} 篇相关论文（{revisions} 篇修订）"
        return prefix + f"{len(selected)} 篇相关新投稿"
    return prefix + "今日无相关新投稿"


def _digest_intro(selected: list[dict], stats: dict, en: bool) -> str:
    fetched = int(stats.get("fetched", 0))
    revision_total = int(stats.get("revisions", 0))
    new_count = max(0, fetched - revision_total)
    revisions = revised_count(selected)
    if en:
        source = _count(new_count, "new submission")
        if revision_total:
            source += " and " + _count(revision_total, "revision")
        intro = f"Scanned {source}. Found {_count(len(selected), 'matching paper')}"
        if revisions:
            intro += ", including " + _count(revisions, "revision")
        return intro + "."
    source = f"扫描 {new_count} 篇新投稿"
    if revision_total:
        source += f"和 {revision_total} 篇修订"
    intro = f"{source}，筛出 {len(selected)} 篇相关论文"
    if revisions:
        intro += f"（其中 {revisions} 篇为修订版）"
    return intro + "。"


def _rss_note(en: bool) -> str:
    if en:
        return ("The arXiv API returned an error, so the digest used RSS. "
                "An empty feed may mean the announcement is delayed.")
    return "注意：arXiv API 今天返回错误，已回退到 RSS 列表；如果 RSS 也为空，可能是公告延迟。"


def _empty_message(en: bool) -> tuple[str, str]:
    if en:
        return ("No submissions matched your topics today.",
                "If this continues, check categories and keywords in config.toml.")
    return ("今天没有命中当前研究主题的新投稿。",
            "如果连续多日为空，请检查 config.toml 中的 categories 和 keywords。")


def _topic_heading(topic: dict, count: int, cfg: dict) -> str:
    name = _topic_text(topic["name"], cfg)
    if cfg["digest"]["language"] == "en":
        return f"{name} ({_count(count, 'paper')})"
    return f"{name}（{count} 篇）"


def _footer(cfg: dict, generated_at: str) -> tuple[str, str]:
    path = cfg.get("_config_path", "(unknown)")
    if cfg["digest"]["language"] == "en":
        return f"Generated by my-arxiv-digest at {generated_at}", f"Configuration file: {path}"
    return f"由 my-arxiv-digest 生成于 {generated_at}", f"配置文件：{path}"


def render_text(issue_date: str, selected: list[dict], cfg: dict, stats: dict, generated_at: str) -> str:
    en = cfg["digest"]["language"] == "en"
    lines = [
        f"{_digest_title(cfg)} · {issue_date}",
        "=" * 46,
        _digest_intro(selected, stats, en),
        "",
    ]
    if stats.get("api_error"):
        lines.extend([_rss_note(en), ""])
    if not selected:
        lines.extend([*_empty_message(en), ""])
    for topic, items in select_by_topic(selected, cfg):
        lines.extend([f"## {_topic_heading(topic, len(items), cfg)}", ""])
        description = _topic_text(topic.get("description"), cfg)
        if description:
            lines.extend([description, ""])
        for index, item in enumerate(items, 1):
            authors = item.get("authors", [])
            author_text = ", ".join(authors[:5]) + (" et al." if len(authors) > 5 else "")
            prefix = "★ " if item.get("followed") else ""
            if item.get("revised"):
                prefix += "[Revised] " if en else "[修订] "
            lines.append(f"{index}. {prefix}{latex_to_text(item['title'])}")
            if author_text:
                lines.append(f"   {author_text}")
            lines.append(
                f"   {item.get('primary_category') or 'arXiv'} · {item.get('published', '')[:10]} · {item['links']['abs']}"
            )
            if item.get("reason"):
                lines.append(f"   {item['reason']}" if en else f"   相关：{item['reason']}")
            if item.get("tldr"):
                lines.append(f"   Summary: {item['tldr']}" if en else f"   一句话：{item['tldr']}")
            abstract = truncate(latex_to_text(item.get("abstract", "")), 520)
            if abstract:
                wrapped = textwrap.fill(
                    abstract, width=88, initial_indent="   ", subsequent_indent="   "
                )
                lines.append(wrapped)
            lines.append("")
    lines.extend([
        "—",
        *_footer(cfg, generated_at),
        "To change topics, edit the configuration and run arxiv-digest collect." if en else
        "回复或修改配置即可调整主题；命令：arxiv-digest collect / render / send",
    ])
    return "\n".join(lines).rstrip() + "\n"


CSS = """
body { margin:0; padding:0; background:#f4f6f8; color:#1f2933;
       font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC",sans-serif; }
.wrap { max-width:760px; margin:0 auto; padding:24px 16px 36px; }
.header { background:linear-gradient(135deg,#1f3a5f,#2f6f8f); color:#fff;
          border-radius:14px; padding:26px 28px; margin-bottom:20px; }
.eyebrow { font-size:11px; letter-spacing:2.4px; text-transform:uppercase; opacity:.75; }
.header h1 { margin:8px 0 6px; font-size:28px; line-height:1.2; font-weight:650; }
.header p { margin:0; font-size:13px; opacity:.9; }
.stats { margin:18px 0 8px; font-size:13px; color:#52606d; }
.topic { margin:26px 0 10px; }
.topic h2 { margin:0; font-size:19px; color:#1f3a5f; border-bottom:2px solid #d9e2ec;
            padding-bottom:7px; }
.topic p { margin:8px 0 0; font-size:12.5px; color:#627d98; line-height:1.55; }
.paper { background:#fff; border:1px solid #e4e7eb; border-radius:12px;
         padding:18px 20px; margin:12px 0; }
.paper h3 { margin:0 0 7px; font-size:17px; line-height:1.42; }
.paper h3 a { color:#12344d; text-decoration:none; }
.meta { font-size:12px; color:#627d98; line-height:1.55; margin-bottom:9px; }
.reason { display:inline-block; background:#fff3c4; color:#7c5a00; border-radius:6px;
          padding:4px 9px; font-size:12px; line-height:1.45; margin:2px 0 9px; }
.follow { display:inline-block; background:#e3f9e5; color:#1f6b3a; border-radius:6px;
          padding:3px 8px; font-size:11.5px; margin-left:6px; }
.revised { display:inline-block; background:#fff4e5; color:#8a4b08; border-radius:6px;
           padding:3px 8px; font-size:11.5px; margin-left:6px; }
.tldr { margin:8px 0; font-size:13.5px; color:#243b53; font-weight:500; line-height:1.6; }
.abstract { margin:8px 0 10px; font-size:13px; color:#3e4c59; line-height:1.65; }
.links { font-size:12.5px; }
.links a, .share summary { color:#2f6f8f; text-decoration:none; margin-right:14px; }
.share, .share summary { display:inline; }
.share summary { cursor:pointer; list-style:none; }
.share summary::-webkit-details-marker { display:none; }
.links a:hover, .share summary:hover { text-decoration:underline; }
.citation { margin-top:10px; padding:10px 12px; background:#f4f6f8; border-radius:6px;
            white-space:pre-wrap; overflow-wrap:anywhere; line-height:1.55;
            -webkit-user-select:all; user-select:all; }
.footer { margin-top:26px; padding-top:14px; border-top:1px solid #d9e2ec;
          font-size:11.5px; color:#829ab1; line-height:1.7; }
.empty { background:#fff; border:1px dashed #bcccdc; border-radius:12px; padding:26px;
         text-align:center; color:#52606d; font-size:14px; }
@media (max-width:600px) {
  .wrap { padding:12px 8px 24px; }
  .header { padding:20px; border-radius:10px; }
  .header h1 { font-size:23px; }
  .paper { padding:14px; }
}
"""


def share_text(item: dict) -> str:
    """Format a plain-text reference without the digest's private annotations."""
    authors = [name for name in map(clean_text, item.get("authors", [])) if name]
    byline = f"{authors[0]}, et al." if len(authors) > 3 else ", ".join(authors)
    title = clean_text(latex_to_text(item["title"]))
    date = (item.get("updated") or item.get("published") or "")[:10]
    url = item.get("links", {}).get("abs")
    if not url and item.get("id"):
        url = f"https://arxiv.org/abs/{item['id']}"
    return "\n".join(line for line in (byline, title, date, url) if line)


# In mail and without JavaScript, the same disclosure shows selectable text.
SHARE_SCRIPT = """<script>
for (const share of document.querySelectorAll(".share")) {
  const trigger = share.querySelector("summary");
  const citation = share.querySelector(".citation");
  const label = trigger.textContent;
  let timer;
  trigger.addEventListener("click", async event => {
    if (share.open) return;
    event.preventDefault();
    clearTimeout(timer);
    trigger.textContent = label;
    try {
      await navigator.clipboard.writeText(citation.textContent);
    } catch {
      share.open = true;
      window.getSelection()?.selectAllChildren(citation);
      return;
    }
    trigger.textContent = trigger.dataset.copied;
    timer = setTimeout(() => { trigger.textContent = label; }, 1800);
  });
}
</script>"""


def _paper_html(item: dict, en: bool) -> str:
    authors = item.get("authors", [])
    author_text = ", ".join(authors[:5]) + (" et al." if len(authors) > 5 else "")
    meta_parts = [
        item.get("primary_category") or "arXiv",
        (item.get("published") or "")[:10],
    ]
    revised = "Revised" if en else "修订"
    followed = "Followed author" if en else "关注作者"
    if item.get("score") is not None:
        meta_parts.append(f"{'Score' if en else '匹配度'} {item['score']:g}")
    if item.get("revised") and item.get("updated"):
        meta_parts.append(f"{revised} {item['updated'][:10]}")
    meta = " · ".join(part for part in meta_parts if part)
    follow_badge = f'<span class="follow">★ {followed}</span>' if item.get("followed") else ""
    revised_badge = f'<span class="revised">{revised}</span>' if item.get("revised") else ""
    reason = (
        f'<div class="reason">{html_escape(item["reason"])}</div>'
        if item.get("reason")
        else ""
    )
    tldr = (
        f'<p class="tldr">{html_escape(item["tldr"])}</p>'
        if item.get("tldr")
        else ""
    )
    abstract = truncate(latex_to_text(item.get("abstract", "")), 760)
    abstract_html = f'<p class="abstract">{html_escape(abstract)}</p>' if abstract else ""
    links = item.get("links", {})
    link_html = "".join(
        f'<a href="{html_escape(links[key])}" target="_blank" rel="noopener notrack">{label}</a>'
        for key, label in (("abs", "Abstract" if en else "摘要"), ("pdf", "PDF"), ("html", "HTML"))
        if links.get(key)
    )
    share_label, copied = ("Share", "Copied") if en else ("分享", "已复制")
    share = (
        '<details class="share">'
        f'<summary aria-live="polite" data-copied="{copied}">{share_label}</summary>'
        f'<div class="citation">{html_escape(share_text(item))}</div>'
        '</details>'
    )
    return f"""
    <div class="paper">
      <h3><a href="{html_escape(links.get('abs', ''))}" target="_blank" rel="noopener notrack">{html_escape(latex_to_text(item['title']))}</a></h3>
      <div class="meta">{html_escape(author_text)}{' · ' if author_text else ''}{html_escape(meta)}{follow_badge}{revised_badge}</div>
      {reason}
      {tldr}
      {abstract_html}
      <div class="links">{link_html}{share}</div>
    </div>"""


def render_html(issue_date: str, selected: list[dict], cfg: dict, stats: dict, generated_at: str) -> str:
    en = cfg["digest"]["language"] == "en"
    api_note = ""
    if stats.get("api_error"):
        api_note = (
            '<p style="background:#fff4e5;color:#8a4b08;border-radius:8px;'
            'padding:10px 12px;font-size:13px;">'
            f"{_rss_note(en)}"
            "</p>"
        )
    groups = select_by_topic(selected, cfg)
    body = []
    if not selected:
        body.append('<div class="empty">' + "<br>".join(_empty_message(en)) + "</div>")
    for topic, items in groups:
        description = _topic_text(topic.get("description"), cfg)
        heading = _topic_heading(topic, len(items), cfg)
        body.append(f'<div class="topic"><h2>{html_escape(heading)}</h2>')
        if description:
            body.append(f"<p>{html_escape(description)}</p>")
        body.append("</div>")
        body.extend(_paper_html(item, en) for item in items)
    body_html = "\n".join(body)
    topics = (", " if en else "、").join(_topic_text(t["name"], cfg) for t in cfg["topics"])
    generated, config = _footer(cfg, generated_at)
    hint = (
        "To change topics, edit the configuration and run <code>arxiv-digest collect</code>. "
        "To run the digest manually, use <code>arxiv-digest run</code>." if en else
        "调整主题：编辑配置后运行 <code>arxiv-digest collect</code>；手动复跑：<code>arxiv-digest run</code>。"
    )
    return f"""<!doctype html>
<html lang="{'en' if en else 'zh-CN'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_digest_title(cfg)} · {html_escape(issue_date)}</title>
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
  <div class="header">
    <div class="eyebrow">{_digest_title(cfg)}</div>
    <h1>{html_escape(issue_date)}</h1>
    <p>{_digest_intro(selected, stats, en)}</p>
    {api_note}
  </div>
  <div class="stats">{'Topics: ' if en else '主题：'}{html_escape(topics)}</div>
  {body_html}
  <div class="footer">
    {html_escape(generated)}<br>
    {html_escape(config)}<br>
    {hint}
  </div>
</div>
{SHARE_SCRIPT if selected else ""}
</body>
</html>
"""


def render_issue(issue_dir: Path, cfg: dict, selected: list[dict]) -> dict:
    issue = read_json(issue_dir / "issue.json", {})
    stats = issue.get("stats", {})
    generated_at = dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    text = render_text(issue_dir.name, selected, cfg, stats, generated_at)
    page = render_html(issue_dir.name, selected, cfg, stats, generated_at)
    atomic_write_text(issue_dir / "digest.txt", text)
    atomic_write_text(issue_dir / "digest.html", page)
    meta = {
        "date": issue_dir.name,
        "selected": len(selected),
        "rendered_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "generated_at": generated_at,
        "stats": stats,
        "subject": build_subject(issue_dir.name, selected, cfg),
    }
    write_json(issue_dir / "meta.json", meta)
    return meta


# --------------------------------------------------------------------------- e-mail


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key.strip()] = value
    return values


def keychain_get(service: str, account: str) -> str | None:
    if sys.platform != "darwin":
        return None
    try:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", service, "-a", account, "-w"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def resolve_credentials(cfg: dict) -> tuple[str | None, str | None]:
    email = cfg["email"]
    env_file = Path(email["env_file"]).expanduser()
    file_values = read_env_file(env_file)
    username_name = email.get("username_env", "MAILJET_API_KEY")
    password_name = email.get("password_env", "MAILJET_SECRET_KEY")
    username = os.environ.get(username_name) or file_values.get(username_name)
    password = os.environ.get(password_name) or file_values.get(password_name)
    service = clean_text(email.get("keychain_service"))
    if service:
        username = username or keychain_get(service, "mailjet-api-key")
        password = password or keychain_get(service, "mailjet-secret-key")
    return username, password


def send_email(cfg: dict, subject: str, text: str, html_body: str, to_override: list[str] | None = None) -> None:
    email = cfg["email"]
    recipients = to_override or email.get("to") or []
    if not recipients:
        raise DigestError("email.to is empty; set at least one recipient")
    username, password = resolve_credentials(cfg)
    if not username or not password:
        env_file = email.get("env_file", "~/.config/my-arxiv-digest/env")
        raise DigestError(
            "SMTP credentials are missing.\n"
            f"Set {email.get('username_env')} and {email.get('password_env')} in the "
            f"environment or in {env_file} (mode 600).\n"
            "Interactive setup: arxiv-digest setup-email"
        )

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = email["from"]
    message["To"] = ", ".join(recipients)
    message["Date"] = formatdate(localtime=True)
    sender_domain = parseaddr(email["from"])[1].rpartition("@")[2]
    message["Message-ID"] = make_msgid(domain=sender_domain or None)
    # Keep arXiv URLs direct; Mailjet otherwise rewrites them through mjt.lu.
    message["X-Mailjet-TrackClick"] = "0"
    message.set_content(text, charset="utf-8")
    message.add_alternative(html_body, subtype="html", charset="utf-8")

    context = ssl.create_default_context()
    try:
        if email.get("ssl"):
            with smtplib.SMTP_SSL(email["host"], email["port"], timeout=40, context=context) as smtp:
                smtp.login(username, password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(email["host"], email["port"], timeout=40) as smtp:
                smtp.ehlo()
                if email.get("starttls", True):
                    smtp.starttls(context=context)
                    smtp.ehlo()
                smtp.login(username, password)
                smtp.send_message(message)
    except smtplib.SMTPException as exc:
        raise DigestError(f"SMTP send failed: {exc}") from exc
    except OSError as exc:
        raise DigestError(f"SMTP connection failed: {exc}") from exc


# --------------------------------------------------------------------------- schedule


def schedule_plist_path() -> Path:
    return Path("~/Library/LaunchAgents").expanduser() / f"{LABEL}.plist"


def schedule_status(cfg: dict) -> dict:
    plist = schedule_plist_path()
    status = {
        "platform": sys.platform,
        "label": LABEL,
        "plist": str(plist),
        "installed": plist.exists(),
        "loaded": False,
        "time": clean_text(cfg.get("schedule", {}).get("time", "10:00")),
    }
    if plist.exists():
        try:
            with plist.open("rb") as handle:
                payload = plistlib.load(handle)
            interval = payload.get("StartCalendarInterval") or {}
            if "Hour" in interval and "Minute" in interval:
                status["time"] = f"{int(interval['Hour']):02d}:{int(interval['Minute']):02d}"
        except (OSError, plistlib.InvalidFileException, ValueError):
            status["plist_error"] = True
    if sys.platform == "darwin":
        result = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"],
            capture_output=True,
            text=True,
        )
        status["loaded"] = result.returncode == 0
        if result.returncode == 0:
            match = re.search(r"state = ([^\n]+)", result.stdout)
            status["state"] = match.group(1).strip() if match else None
    return status


def install_schedule(cfg: dict, config_path: Path, time_value: str | None = None) -> dict:
    if sys.platform != "darwin":
        raise DigestError("launchd installation is macOS-only; use cron on other platforms")
    hour, minute = parse_hhmm(time_value or cfg.get("schedule", {}).get("time", "10:00"))
    plist = schedule_plist_path()
    plist.parent.mkdir(parents=True, exist_ok=True)
    state_dir = Path(cfg["digest"]["state_dir"])
    (state_dir / "logs").mkdir(parents=True, exist_ok=True)

    payload = {
        "Label": LABEL,
        "ProgramArguments": [
            sys.executable,
            str(CLI_PATH),
            "--config",
            str(config_path.resolve()),
            "run",
        ],
        "WorkingDirectory": str(Path.home()),
        "EnvironmentVariables": {
            "PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "PYTHONUNBUFFERED": "1",
        },
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "RunAtLoad": False,
        "ProcessType": "Background",
        "StandardOutPath": str(state_dir / "logs" / "launchd.out.log"),
        "StandardErrorPath": str(state_dir / "logs" / "launchd.err.log"),
    }
    with plist.open("wb") as handle:
        plistlib.dump(payload, handle)
    os.chmod(plist, 0o644)

    subprocess.run(
        ["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"],
        capture_output=True,
        text=True,
    )
    result = subprocess.run(
        ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        result = subprocess.run(
            ["launchctl", "load", "-w", str(plist)],
            capture_output=True,
            text=True,
        )
    if result.returncode != 0:
        raise DigestError(f"launchctl could not load {plist}: {result.stderr.strip()}")
    subprocess.run(
        ["launchctl", "enable", f"gui/{os.getuid()}/{LABEL}"],
        capture_output=True,
        text=True,
    )

    now = dt.datetime.now()
    next_run = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if next_run <= now:
        next_run += dt.timedelta(days=1)
    return {
        "installed": True,
        "plist": str(plist),
        "time": f"{hour:02d}:{minute:02d}",
        "next_run": next_run.isoformat(timespec="minutes"),
        "label": LABEL,
    }


def remove_schedule() -> dict:
    if sys.platform == "darwin":
        subprocess.run(
            ["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"],
            capture_output=True,
            text=True,
        )
    plist = schedule_plist_path()
    removed = False
    if plist.exists():
        plist.unlink()
        removed = True
    return {"removed": removed, "plist": str(plist)}


# --------------------------------------------------------------------------- commands


def cmd_init(args: argparse.Namespace) -> dict:
    config_path = config_path_from(args.config)
    if config_path.exists() and not args.force:
        raise DigestError(f"config already exists: {config_path} (use --force to overwrite)")
    source = EXAMPLE_CONFIG
    if not source.exists():
        raise DigestError(f"missing example config: {source}")
    config_path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(config_path.parent, 0o700)
    shutil.copyfile(source, config_path)
    os.chmod(config_path, 0o600)
    cfg, _ = load_config(str(config_path))
    ensure_dirs(cfg)
    print(json.dumps({
        "config": str(config_path),
        "language": cfg["digest"]["language"],
        "output_dir": cfg["digest"]["output_dir"],
        "state_dir": cfg["digest"]["state_dir"],
        "topics": [topic["name"] for topic in cfg["topics"]],
        "next": "arxiv-digest collect",
    }, ensure_ascii=False, indent=2))
    return {"config": str(config_path)}


def _collect(cfg: dict, args: argparse.Namespace) -> dict:
    issue_date, start, end = resolve_window(cfg, args.date, args.hours)
    log(f"issue {issue_date}: window {start:%Y-%m-%d %H:%M} → {end:%Y-%m-%d %H:%M} UTC")
    today = dt.datetime.now(ZoneInfo(cfg["digest"]["timezone"])).date().isoformat()

    from_rss = False
    try:
        papers, stats = fetch_arxiv(cfg, start, end)
    except DigestError as exc:
        if issue_date != today:
            raise
        log(f"arXiv API failed ({exc}); falling back to the per-category RSS listing")
        papers, stats = fetch_rss_papers(cfg)
        stats["api_error"] = str(exc)[:500]
        from_rss = True

    if issue_date == today and not from_rss:
        revisions, revision_stats = fetch_revisions(cfg)
        if revisions:
            papers = merge_revisions(papers, revisions)
        stats.update(revision_stats)
        stats["fetched"] = len(papers)
    elif from_rss:
        stats["revisions"] = sum(1 for paper in papers if paper.get("revised"))
        stats["fetched"] = len(papers)
    else:
        stats["revisions"] = 0

    state = StateStore(Path(cfg["digest"]["state_dir"]))
    resolve_author_rules(cfg, state)
    matched = score_papers(papers, cfg)
    if not args.include_seen:
        seen = state.load_seen()["seen"]

        def is_unseen(paper: dict) -> bool:
            entry = seen.get(paper["id"])
            if paper.get("revised"):
                return not entry or entry.get("version") != paper.get("version")
            return entry is None

        matched = [paper for paper in matched if is_unseen(paper)]
    matched = cap_candidates(matched, cfg)

    out = issue_directory(cfg, issue_date)
    out.mkdir(parents=True, exist_ok=True)
    stats.update({
        "matched": len(matched),
        "unique": len(papers),
        "new": len(matched),
        "window_start": start.isoformat(timespec="seconds"),
        "window_end": end.isoformat(timespec="seconds"),
        "scanned_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    })
    topic_counts = {topic["name"]: sum(
        1 for paper in matched if paper.get("best_topic") == topic["name"]
    ) for topic in cfg["topics"]}
    follow_count = sum(
        1 for paper in matched if paper.get("best_topic") == cfg["follow"]["topic_name"]
    )
    if follow_count:
        topic_counts[cfg["follow"]["topic_name"]] = follow_count
    issue = {
        "date": issue_date,
        "source": "arxiv",
        "stats": stats,
        "topics": topic_counts,
    }
    write_json(out / "issue.json", issue)
    write_json(out / "candidates.json", matched)
    write_candidates_markdown(out / "candidates.md", issue_date, matched, cfg, stats)
    write_json(out / "selected.json", {
        "date": issue_date,
        "mode": "auto",
        "papers": auto_select(matched, cfg),
    })
    return {
        "issue": issue_date,
        "issue_dir": str(out),
        "stats": stats,
        "topics": issue["topics"],
        "candidates_md": str(out / "candidates.md"),
        "selected_json": str(out / "selected.json"),
    }


def cmd_collect(args: argparse.Namespace) -> dict:
    cfg, _ = load_config(args.config)
    ensure_dirs(cfg)
    summary = _collect(cfg, args)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def write_candidates_markdown(
    path: Path, issue_date: str, papers: list[dict], cfg: dict, stats: dict
) -> None:
    en = cfg["digest"]["language"] == "en"
    follow = follow_topic_spec(cfg)
    follow_name = _topic_text(follow["name"], cfg)
    window = f"{stats.get('window_start')} → {stats.get('window_end')}"
    fetched, total = stats.get("fetched"), stats.get("total_available")
    example = '`{"papers": [{"id": "2611.05339", "topic": "...", "reason": "...", "tldr": "..."}]}`'
    if en:
        lines = [
            f"# arXiv candidates — {issue_date}",
            "",
            f"Window (UTC): {window}  ",
            f"Fetched: {fetched} · candidates: {len(papers)} · total in window: {total}",
            "",
            "To adjust the automatic selection, edit `selected.json` before running `arxiv-digest render`.",
            f'★ marks papers by followed authors. Those outside your topics appear under "{follow_name}".',
            f"Format: {example}",
        ]
    else:
        lines = [
            f"# arXiv 候选论文 — {issue_date}",
            "",
            f"时间范围（UTC）：{window}  ",
            f"已获取：{fetched} · 候选论文：{len(papers)} · 时间范围内共 {total} 篇",
            "",
            "如需调整自动筛选结果，请先编辑 `selected.json`，再运行 `arxiv-digest render`。",
            f"★ 表示论文包含你关注的作者。未命中其他主题的论文列在“{follow_name}”下。",
            f"格式：{example}",
        ]
    lines.extend(["", "## Topics" if en else "## 主题", ""])
    for topic in [follow, *cfg["topics"]]:
        count = sum(1 for paper in papers if paper.get("best_topic") == topic["name"])
        if topic is follow and not count:
            continue
        name = _topic_text(topic["name"], cfg)
        description = _topic_text(topic.get("description"), cfg)
        lines.append(f"- **{name}** ({count})" + (f" — {description}" if description else ""))
    lines.extend([
        "",
        "## Quick index" if en else "## 索引",
        "",
        "| # | Score | Topic | arXiv | Title |" if en else "| # | 匹配度 | 主题 | arXiv | 标题 |",
        "|---|---|---|---|---|",
    ])
    for index, paper in enumerate(papers, 1):
        best = _topic_text(paper.get("best_topic"), cfg)
        lines.append(
            f"| {index} | {paper['score']:g} | {md_escape(best)} | "
            f"[{paper['id']}]({paper['links']['abs']}) | {'★ ' if paper.get('followed') else ''}{md_escape(latex_to_text(paper['title']))} |"
        )
    lines.extend(["", "## Papers" if en else "## 论文", ""])
    for index, paper in enumerate(papers, 1):
        matches = " · ".join(
            f"{_topic_text(match['topic'], cfg)} [{', '.join(match['hits'][:5])}] ({match['score']:g})"
            for match in paper.get("topic_matches", [])
        )
        authors = ", ".join(paper.get("authors", [])[:8])
        if len(paper.get("authors", [])) > 8:
            authors += " et al."
        badge = "★ " if paper.get("followed") else ""
        if paper.get("revised"):
            badge += "[Revised] " if en else "[修订] "
        primary = f"- **{'Primary category' if en else '主分类'}**: {paper.get('primary_category')}"
        primary += f" · {'published' if en else '发表'} {paper.get('published', '')[:10]}"
        if paper.get("revised") and paper.get("updated"):
            primary += f" · {'revised' if en else '修订'} {paper['updated'][:10]}"
        lines.extend([
            f"### {index}. `{paper['id']}` — {badge}{latex_to_text(paper['title'])}",
            "",
            f"- **{'Score' if en else '匹配度'}**: {paper['score']:g}",
            f"- **{'Topics' if en else '主题'}**: {matches}",
            f"- **{'Authors' if en else '作者'}**: {authors}",
            primary,
            f"- **{'Links' if en else '链接'}**: [abs]({paper['links']['abs']}) · [PDF]({paper['links']['pdf']})",
            "",
            truncate(latex_to_text(paper.get("abstract", "")), 1100),
            "",
        ])
    atomic_write_text(path, "\n".join(lines).rstrip() + "\n")


def _load_issue(cfg: dict, date: str | None) -> tuple[str, Path, list[dict], list[dict]]:
    issue_date = date or latest_issue_date(cfg)
    if not issue_date:
        raise DigestError("no issue found; run collect first")
    out = issue_directory(cfg, issue_date)
    candidates = read_json(out / "candidates.json", None)
    if candidates is None:
        raise DigestError(f"no candidates.json in {out}; run collect first")
    selected = load_or_build_selection(out, candidates, cfg)
    return issue_date, out, candidates, selected


def cmd_render(args: argparse.Namespace) -> dict:
    cfg, _ = load_config(args.config)
    ensure_dirs(cfg)
    issue_date, out, candidates, selected = _load_issue(cfg, args.date)
    if args.selection:
        selection_path = Path(args.selection).expanduser()
        selected = validate_selection(read_json(selection_path, {}), candidates, cfg, selection_path)
        write_json(out / "selected.json", {
            "date": issue_date,
            "mode": "manual",
            "papers": [
                {"id": item["id"], "topic": item["topic"], "reason": item["reason"], "tldr": item["tldr"]}
                for item in selected
            ],
        })
    meta = render_issue(out, cfg, selected)
    summary = {
        "issue": issue_date,
        "selected": len(selected),
        "html": str(out / "digest.html"),
        "text": str(out / "digest.txt"),
        "subject": meta["subject"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def _send_selected(cfg: dict, issue_date: str, out: Path, selected: list[dict], args) -> dict:
    sent_path = out / "sent.json"
    if sent_path.exists() and not args.force:
        return {"status": "already_sent", "issue": issue_date, "sent": read_json(sent_path, {})}
    if not selected:
        if not cfg["digest"]["send_empty"]:
            write_json(out / "skipped.json", {
                "status": "empty",
                "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "issue": issue_date,
            })
            return {"status": "empty", "issue": issue_date, "sent": False}
    meta = render_issue(out, cfg, selected)
    subject = meta.get("subject") or build_subject(issue_date, selected, cfg)
    text = (out / "digest.txt").read_text(encoding="utf-8")
    page = (out / "digest.html").read_text(encoding="utf-8")
    to_override = [item.strip() for item in (args.to or "").split(",") if item.strip()] or None
    if args.dry_run:
        return {
            "status": "dry_run",
            "issue": issue_date,
            "subject": subject,
            "recipients": to_override or cfg["email"]["to"],
            "selected": len(selected),
            "html": str(out / "digest.html"),
            "text": str(out / "digest.txt"),
        }
    # Keep the clipboard script in the local browser preview only.
    send_email(cfg, subject, text, page.replace(SHARE_SCRIPT, ""), to_override=to_override)
    state = StateStore(Path(cfg["digest"]["state_dir"]))
    reviewed = read_json(out / "candidates.json", selected) or selected
    state.mark_seen(reviewed, issue_date)
    sent = {
        "status": "sent",
        "issue": issue_date,
        "sent_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "subject": subject,
        "recipients": to_override or cfg["email"]["to"],
        "papers": len(selected),
    }
    write_json(sent_path, sent)
    return sent


def cmd_send(args: argparse.Namespace) -> dict:
    cfg, _ = load_config(args.config)
    ensure_dirs(cfg)
    issue_date, out, _candidates, selected = _load_issue(cfg, args.date)
    result = _send_selected(cfg, issue_date, out, selected, args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def cmd_run(args: argparse.Namespace) -> dict:
    cfg, config_path = load_config(args.config)
    ensure_dirs(cfg)
    state = StateStore(Path(cfg["digest"]["state_dir"]))
    try:
        issue_date = args.date or resolve_window(cfg)[0]
        out = issue_directory(cfg, issue_date)
        if (out / "sent.json").exists() and not args.force:
            result = {"status": "already_sent", "issue": issue_date, "sent": read_json(out / "sent.json", {})}
            state.record_run("already_sent", issue=issue_date, result="already_sent")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return result

        attempts = 1
        if getattr(args, "retry_empty", False) and not args.dry_run:
            attempts += max(0, int(cfg["digest"].get("empty_retry_attempts", 2)))

        result = None
        meta = None
        for attempt in range(attempts):
            if attempt == 0 and args.reuse and (out / "candidates.json").exists():
                log(f"reusing existing candidates in {out}")
            else:
                log("collecting candidates" if attempt == 0 else "re-collecting candidates")
                if args.force:
                    args.include_seen = True
                _collect(cfg, args)

            candidates = read_json(out / "candidates.json", [])
            selected = auto_select(candidates, cfg)
            write_json(out / "selected.json", {"date": issue_date, "mode": "auto", "papers": selected})
            selected = validate_selection({"papers": selected}, candidates, cfg, out / "selected.json")

            if not selected and attempt < attempts - 1:
                delay_minutes = max(1, int(cfg["digest"].get("empty_retry_delay_minutes", 30)))
                log(
                    f"no candidates; arXiv may still be indexing, retrying in "
                    f"{delay_minutes} min ({attempt + 1}/{attempts - 1})"
                )
                time.sleep(delay_minutes * 60)
                args.date = issue_date
                args.reuse = False
                continue

            meta = render_issue(out, cfg, selected)
            result = _send_selected(cfg, issue_date, out, selected, args)
            result.setdefault("selected", len(selected))
            result.setdefault("subject", meta["subject"])
            break

        if result is None:
            raise DigestError("run produced no result")
        state.record_run("ok" if result.get("status") in ("sent", "empty", "dry_run", "already_sent") else "error",
                         issue=issue_date, result=result.get("status"))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result
    except Exception as exc:
        state.record_run("error", error=str(exc), issue=args.date or "")
        raise


def cmd_test_email(args: argparse.Namespace) -> dict:
    cfg, _ = load_config(args.config)
    recipients = [item.strip() for item in (args.to or "").split(",") if item.strip()] or cfg["email"]["to"]
    username, password = resolve_credentials(cfg)
    en = cfg["digest"]["language"] == "en"
    title = "Configuration test" if en else "配置测试"
    topic_names = [_topic_text(topic["name"], cfg) for topic in cfg["topics"]]
    recipient_line = ("Recipients: " if en else "收件人：") + ", ".join(recipients)
    topic_line = ("Topics: " if en else "主题：") + ", ".join(topic_names)
    category_line = ("Categories: " if en else "类别：") + ", ".join(cfg["arxiv"]["categories"])
    text = "\n".join([
        f"my-arxiv-digest {title}", "",
        recipient_line,
        f"Topics: {len(topic_names)}" if en else f"主题数：{len(topic_names)}",
        category_line, "",
        *(f"- {name}" for name in topic_names), "",
        "If you received this message, your SMTP settings work." if en else
        "如果你收到这封邮件，SMTP 配置可用。",
        "",
    ])
    page = f"""<!doctype html><html lang="{'en' if en else 'zh-CN'}"><head><meta charset="utf-8"><style>{CSS}</style></head>
<body><div class="wrap"><div class="header"><div class="eyebrow">{_digest_title(cfg)}</div>
<h1>{title}</h1><p>{'SMTP delivery and email rendering work.' if en else 'SMTP 连接与邮件渲染正常。'}</p></div>
<div class="paper"><h3>{html_escape(recipient_line)}</h3>
<p class="abstract">{html_escape(topic_line)}</p>
<p class="abstract">{html_escape(category_line)}</p></div>
<div class="footer">{'Generated by my-arxiv-digest' if en else '由 my-arxiv-digest 生成'}</div></div></body></html>"""
    result = {
        "recipients": recipients,
        "credentials": bool(username and password),
        "subject": f"{_subject_prefix(cfg)} · {title}",
    }
    if args.dry_run:
        result["status"] = "dry_run"
    else:
        send_email(cfg, result["subject"], text, page, to_override=recipients)
        result["status"] = "sent"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def cmd_setup_email(args: argparse.Namespace) -> dict:
    cfg, _ = load_config(args.config)
    email = cfg["email"]
    if args.check:
        username, password = resolve_credentials(cfg)
        result = {
            "credentials": bool(username and password),
            "env_file": email["env_file"],
            "env_file_exists": Path(email["env_file"]).expanduser().exists(),
            "keychain_service": email.get("keychain_service") or None,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result

    if args.from_stdin:
        values = [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]
        if len(values) < 2:
            raise DigestError("--from-stdin expects two lines: API key, then secret")
        username, password = values[0], values[1]
    else:
        if not sys.stdin.isatty():
            raise DigestError("setup-email needs a terminal, or use --from-stdin")
        username = getpass.getpass("Mailjet API key: ").strip()
        password = getpass.getpass("Mailjet secret key: ").strip()
    if not username or not password:
        raise DigestError("both key and secret are required")

    if args.keychain:
        service = clean_text(email.get("keychain_service")) or "my-arxiv-digest"
        for account, secret in (("mailjet-api-key", username), ("mailjet-secret-key", password)):
            result = subprocess.run(
                ["/usr/bin/security", "add-generic-password", "-U", "-s", service, "-a", account, "-w", secret],
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                raise DigestError(f"could not store credential in Keychain: {result.stderr.strip()}")
        result = {"stored": "keychain", "service": service}
    else:
        env_path = Path(email["env_file"]).expanduser()
        env_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(env_path.parent, 0o700)
        content = (
            "# my-arxiv-digest SMTP credentials; keep this file private.\n"
            f"{email.get('username_env', 'MAILJET_API_KEY')}={username}\n"
            f"{email.get('password_env', 'MAILJET_SECRET_KEY')}={password}\n"
        )
        atomic_write_text(env_path, content, mode=0o600)
        result = {"stored": "env_file", "path": str(env_path)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def cmd_authors(args: argparse.Namespace) -> dict:
    cfg, _ = load_config(args.config)
    path = Path(cfg["follow"]["file"])
    lines = read_authors_file(path)
    action = args.action
    if action in ("add", "remove") and not args.names:
        raise DigestError(f"authors {action} needs at least one name or rule")
    if action == "add":
        for line in args.names:
            if line.strip() and line.strip() not in lines:
                lines.append(line.strip())
        write_authors_file(path, lines)
    elif action == "remove":
        drop_exact = {line.strip() for line in args.names if "|" in line}
        drop_names = {clean_text(line).casefold() for line in args.names if "|" not in line}
        kept = []
        for line in lines:
            if line in drop_exact:
                continue
            if parse_author_rule(line)["name"].casefold() in drop_names:
                continue
            kept.append(line)
        lines = kept
        write_authors_file(path, lines)
    elif action == "clear":
        lines = []
        write_authors_file(path, lines)
    if action != "list":
        cfg, _ = load_config(args.config)

    file_rules = [rule for rule in cfg["author_rules"] if rule["source"] == "file"]
    result = {
        "action": action,
        "file": str(path),
        "file_authors": unique_names([rule["name"] for rule in file_rules]),
        "file_rules": [
            {
                "name": rule["name"],
                "categories": rule["categories"],
                "coauthors": rule["coauthors"],
                "exclude_coauthors": rule["exclude_coauthors"],
                "arxiv_author": rule["arxiv_author"],
            }
            for rule in file_rules
        ],
        "static_authors": cfg["watch_authors"],
        "followed_authors": cfg["followed_authors"],
        "note": "static_authors come from watch_authors in config.toml; rules are top-to-bottom",
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def cmd_status(args: argparse.Namespace) -> dict:
    cfg, config_path = load_config(args.config)
    username, password = resolve_credentials(cfg)
    state = StateStore(Path(cfg["digest"]["state_dir"]))
    last = state.last_run()
    latest = latest_issue_date(cfg)
    sent = None
    if latest:
        sent = read_json(issue_directory(cfg, latest) / "sent.json", None)
    status = {
        "config": str(config_path),
        "language": cfg["digest"]["language"],
        "topics": [{"name": topic["name"], "keywords": len(topic["keywords"])} for topic in cfg["topics"]],
        "categories": cfg["arxiv"]["categories"],
        "email": {
            "to": cfg["email"]["to"],
            "credentials": bool(username and password),
            "env_file": cfg["email"]["env_file"],
            "env_file_exists": Path(cfg["email"]["env_file"]).expanduser().exists(),
            "keychain_service": cfg["email"].get("keychain_service") or None,
        },
        "follow": {
            "file": cfg["follow"]["file"],
            "topic_name": cfg["follow"]["topic_name"],
            "static_authors": cfg["watch_authors"],
            "file_rules": [
                {
                    "name": rule["name"],
                    "categories": rule["categories"],
                    "coauthors": rule["coauthors"],
                    "arxiv_author": rule["arxiv_author"],
                }
                for rule in cfg["author_rules"] if rule["source"] == "file"
            ],
            "followed_authors": cfg["followed_authors"],
            "author_cache_days": cfg["follow"]["author_cache_days"],
        },
        "schedule": schedule_status(cfg),
        "last_run": last,
        "latest_issue": latest,
        "latest_sent": sent,
        "seen_papers": len(state.load_seen()["seen"]),
    }
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return status


def cmd_schedule(args: argparse.Namespace) -> dict:
    cfg, config_path = load_config(args.config)
    if args.action == "install":
        result = install_schedule(cfg, config_path, args.time)
    elif args.action == "remove":
        result = remove_schedule()
    else:
        result = schedule_status(cfg)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


# --------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="path to config.toml (default: ~/.config/my-arxiv-digest/config.toml)",
    )

    parser = argparse.ArgumentParser(
        prog="arxiv-digest",
        description="Daily arXiv digest for a small set of research topics.",
        parents=[common],
    )
    parser.set_defaults(config=None)
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init", parents=[common], help="create a config from the example")
    init.add_argument("--force", action="store_true", help="overwrite an existing config")
    init.set_defaults(func=cmd_init)

    collect = subparsers.add_parser("collect", parents=[common], help="fetch and rank candidates")
    collect.add_argument("--date", help="issue date YYYY-MM-DD (default: latest listing)")
    collect.add_argument("--hours", type=int, help="lookback window in hours")
    collect.add_argument("--include-seen", action="store_true", help="do not drop previously sent papers")
    collect.set_defaults(func=cmd_collect)

    render = subparsers.add_parser("render", parents=[common], help="render HTML/text from selected.json")
    render.add_argument("--date", help="issue date (default: latest)")
    render.add_argument("--selection", help="use this selection JSON instead of selected.json")
    render.set_defaults(func=cmd_render)

    send = subparsers.add_parser("send", parents=[common], help="send the rendered issue")
    send.add_argument("--date", help="issue date (default: latest)")
    send.add_argument("--to", help="comma-separated recipient override")
    send.add_argument("--dry-run", action="store_true", help="render and report without sending")
    send.add_argument("--force", action="store_true", help="send even if sent.json exists")
    send.set_defaults(func=cmd_send)

    run = subparsers.add_parser("run", parents=[common], help="collect, auto-select, render, and send")
    run.add_argument("--date", help="issue date YYYY-MM-DD")
    run.add_argument("--hours", type=int, help="lookback window in hours")
    run.add_argument("--to", help="comma-separated recipient override")
    run.add_argument("--dry-run", action="store_true", help="do everything except SMTP send")
    run.add_argument("--force", action="store_true", help="ignore sent.json and seen state")
    run.add_argument("--reuse", action="store_true", help="reuse candidates.json if present")
    run.add_argument(
        "--retry-empty",
        action="store_true",
        help="when no candidates match, re-collect after a delay",
    )
    run.set_defaults(func=cmd_run, include_seen=False)

    test = subparsers.add_parser("test-email", parents=[common], help="send a small configuration test")
    test.add_argument("--to", help="comma-separated recipient override")
    test.add_argument("--dry-run", action="store_true")
    test.set_defaults(func=cmd_test_email)

    setup = subparsers.add_parser("setup-email", parents=[common], help="store SMTP credentials")
    setup.add_argument("--keychain", action="store_true", help="store in macOS Keychain instead of an env file")
    setup.add_argument("--from-stdin", action="store_true", help="read key and secret from stdin (two lines)")
    setup.add_argument("--check", action="store_true", help="report whether credentials are available")
    setup.set_defaults(func=cmd_setup_email)

    authors = subparsers.add_parser("authors", parents=[common], help="manage followed authors")
    authors.add_argument("action", choices=["list", "add", "remove", "clear"])
    authors.add_argument("names", nargs="*", help="author name(s) for add/remove")
    authors.set_defaults(func=cmd_authors)

    status = subparsers.add_parser("status", parents=[common], help="show configuration and schedule state")
    status.set_defaults(func=cmd_status)

    schedule = subparsers.add_parser("schedule", parents=[common], help="manage the launchd schedule")
    schedule.add_argument("action", choices=["install", "status", "remove"])
    schedule.add_argument("--time", help="HH:MM local time for install (default: config schedule.time)")
    schedule.set_defaults(func=cmd_schedule)
    return parser


def extract_config_arg(argv: list[str]) -> str | None:
    """Find --config anywhere on the command line.

    The value must survive both ``--config PATH status`` and
    ``status --config PATH``; argparse otherwise lets the subparser default
    overwrite a value parsed before the subcommand.
    """
    for index, token in enumerate(argv):
        if token == "--config" and index + 1 < len(argv):
            return argv[index + 1]
        if token.startswith("--config="):
            return token.split("=", 1)[1]
    return None


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(raw_argv)
    if getattr(args, "config", None) is None:
        args.config = extract_config_arg(raw_argv)
    try:
        args.func(args)
        return 0
    except DigestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
