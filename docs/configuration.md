# Configuration and operations

## Paths

| Item | Default | Override |
|---|---|---|
| Config | `~/.config/my-arxiv-digest/config.toml` | `--config PATH` or `ARXIV_DIGEST_CONFIG` |
| Issues | `~/.local/share/my-arxiv-digest/issues/` | `digest.output_dir` |
| State | `~/.local/state/my-arxiv-digest/` | `digest.state_dir` |
| Followed authors | `~/.config/my-arxiv-digest/authors.txt` | `follow.file` |
| Credentials | `~/.config/my-arxiv-digest/env` | `email.env_file` |
| launchd plist | `~/Library/LaunchAgents/com.minyez.arxiv-digest.plist` | — |

`--config` works before or after the subcommand.

## First-time setup

Run `arxiv-digest init` only if you need a new configuration. It copies the [bundled example](../src/config.example.toml) and refuses to overwrite an existing file unless you pass `--force`. Set your topics, SMTP sender and recipient list before enabling scheduled delivery.

```bash
arxiv-digest setup-email
arxiv-digest setup-email --check
```

The first command prompts for the credentials and writes a private file with mode 600. Use `setup-email --keychain` to store them in macOS Keychain. The second command only checks whether the credentials are available. Use `arxiv-digest test-email` to send a test message.

For non-interactive setup, pass the two values on separate lines.

```bash
printf '%s\n%s\n' "$MAILJET_API_KEY" "$MAILJET_SECRET_KEY" \
  | arxiv-digest setup-email --from-stdin
```

The program checks environment variables first, then `email.env_file`, then Keychain. The file uses one `KEY=value` pair per line and accepts an optional `export` prefix and quotes.

## Digest language

Set `language` in the existing `[digest]` section. Choose `"en"` for English or `"zh"` for Chinese. Either setting takes precedence over the system language. To follow the system, omit the field or use the default shown here.

```toml
[digest]
language = "auto"
```

On macOS, the program checks the first entry in Preferred Languages, including when launchd runs the job. If that setting is unavailable or the program runs on another platform, it checks `LC_ALL`, `LC_MESSAGES`, `LANGUAGE` and `LANG` in that order, then the system locale. An English language code such as `en-US` or `en_GB.UTF-8` selects English. All other values, including an unknown language, select Chinese.

Run `arxiv-digest status` to check the effective `language`. It applies to the e-mail subject, plain text and HTML, match explanations, `candidates.md` and the test e-mail. The program translates the bundled topic headings and descriptions. It preserves custom text, paper titles, abstracts and the topic identifiers in saved issues.

To preview a saved issue after changing the language, run `arxiv-digest render --date YYYY-MM-DD`. This regenerates the two digest files locally. The candidate list is written during `collect`.

## Topic syntax

Each `[[topics]]` block defines one topic.

| Field | Meaning |
|---|---|
| `name` | Section heading and the value used in `selected.json` |
| `description` | Shown in the e-mail and candidate list |
| `keywords` | First-pass scoring terms |
| `exclude` | Drop the topic if any term matches title or abstract |
| `authors` | Follow these authors for this topic (`+5`) |
| `categories` | Extra categories with a `+1` bonus for a primary-category match |
| `min_score` | Topic threshold (default `digest.min_score`) |
| `max_per_topic` | Per-topic cap in automatic selection |
| `weight` | Multiply this topic's score (default `1.0`) |

The collector matches whole words without regard to case. Spaces, hyphens and underscores are interchangeable, so `electron-phonon` matches `electron phonon`. List plurals and spelling variants explicitly. Each entry counts once even if it occurs repeatedly.

- `title:GW` counts only in the title.
- `abstract:exciton` counts only in the abstract.
- `re:G[0-9]W[0-9]` is a case-insensitive regular expression.

An `exclude` match rules out the topic before scoring. See [Topic scores](design.md#topic-scores) for the weights and thresholds.

To test a topic, run `arxiv-digest collect --date YYYY-MM-DD` for a date with a known paper. Previously reviewed papers require `--include-seen`. This regenerates the candidate list and selection for that date. Inspect `candidates.md` and adjust the terms or the topic's own threshold as needed.

For example, this topic excludes papers about gravitational waves.

```toml
[[topics]]
name = "GW / BSE / RPA 与低标度电子结构"
description = "准粒子能带、自能、介电屏蔽、Bethe-Salpeter 方程与激子激发态；不包括引力波。"
keywords = ["GW", "G0W0", "self-energy", "Bethe-Salpeter", "BSE", "RPA", "exciton", "excitons", "excitonic"]
exclude = ["gravitational wave", "LIGO", "geographically weighted"]
min_score = 3
max_per_topic = 5
```

## Following authors

The program merges two lists when it reads the configuration.

- Set `watch_authors` at the top of `config.toml`, before the first table header.
- `~/.config/my-arxiv-digest/authors.txt` is the dynamic list, managed by the CLI.

The following commands manage the separate file. The last one clears all rules in that file.

```bash
arxiv-digest authors list
arxiv-digest authors add "Xinguo Ren" "Hong Jiang"
arxiv-digest authors remove "Hong Jiang"
arxiv-digest authors clear
```

Use one rule per line in `authors.txt`. Lines starting with `#` are comments. Names are matched case-insensitively. Separate filters with `|`.

```text
Wei Hu | category=cond-mat.mtrl-sci | coauthor=Jinlong Yang
Meng Zhang | arxiv_author=zhang_m_1
Wei Hu | category=cond-mat.str-el | exclude_coauthor=Some Other Person
```

| Key | Meaning |
|---|---|
| `category` / `categories` | Paper must be in at least one listed arXiv category |
| `coauthor` / `coauthors` | **All** listed coauthors must appear |
| `exclude_coauthor` / `exclude_coauthors` | Reject if any listed name appears |
| `arxiv_author` | arXiv author ID from `https://arxiv.org/a/<id>` for exact paper-ID matching |

Quote the complete rule when adding filters.

```bash
arxiv-digest authors add "Wei Hu | category=cond-mat.mtrl-sci | coauthor=Jinlong Yang"
```

`authors remove "Wei Hu"` removes every rule with that name. Pass the full rule to remove only one line. Run `authors list` to see the parsed rules, then `collect --date YYYY-MM-DD` to verify on a known paper.

`arxiv_author` is the strongest signal. The resolver fetches the author page once per `follow.author_cache_days` (default 1 day), parses its `/abs/` links, and matches candidates by arXiv ID. When the page is available its list is authoritative, so a paper with the same name but a different arXiv ID is excluded. If the page cannot be fetched, the rule falls back to name + filters. A bare name has no protection against homonyms.

The digest marks papers by followed authors with a star (★). A paper that meets no topic threshold still appears under `follow.topic_name`. See [Followed authors](design.md#followed-authors) for the ranking rules.

```toml
[follow]
file = "~/.config/my-arxiv-digest/authors.txt"
topic_name = "关注作者"
description = "关注作者的新论文；不要求关键词命中，优先展示。"
min_score = 5.0
max_per_topic = 5
author_cache_days = 1
```

`follow.topic_name` must not collide with a `[[topics]]` name. Followed papers take priority when the program applies the candidate limit. To find an author ID, open the author's arXiv author page. Its URL contains `/a/<id>`.

## arXiv categories and window

The query combines `arxiv.categories` with any additional categories from the topic profiles.

```text
(cat:A OR cat:B ...) AND submittedDate:[start TO end]
```

The template sets `digest.window_hours` to 72. If you omit it, the program uses 36 hours. A wider window catches late submissions, and `seen.json` filters out previously reviewed papers.

Without `--date`, the window ends at the current time. Before `digest.announce_hour` in `digest.timezone`, the issue carries the previous day's date. With an explicit date, the window ends at the announcement hour on that date or at the current time, whichever comes first.

Saturday and Sunday mornings in Beijing usually have no new listing. Monday morning carries the Thursday–Friday batch, and Tuesday morning carries the Friday–Monday batch.

The Atom API's `submittedDate` filter misses replacements of older papers. For today's issue, the collector also reads `https://rss.arxiv.org/rss/<category>`, keeps `replace` and `replace-cross` entries, requests the metadata by arXiv ID and marks each revision as `Revised` or `修订`. A revision is dropped when `seen.json` already records the same version.

If the Atom API fails for today's issue (403, timeout, malformed response), the collector falls back to the per-category RSS listing and notes the fallback in the digest. Historical `collect --date` runs do not fall back, because RSS only contains the current announcement.

## E-mail

The example uses Mailjet SMTP. Replace the addresses below with your own.

```toml
[email]
host = "in-v3.mailjet.com"
port = 587
starttls = true
ssl = false
from = "arXiv Digest <digest@example.org>"
to = ["reader@example.org"]
username_env = "MAILJET_API_KEY"
password_env = "MAILJET_SECRET_KEY"
```

For another SMTP provider, change `host`, `port`, `starttls` or `ssl`, and `from`. Keep the password separate from `config.toml`.

Each message contains plain text and HTML with inline styles. The HTML uses no remote images or scripts. The program adds `notrack` to the arXiv links and sets `X-Mailjet-TrackClick: 0` to disable click tracking in Mailjet.

## Schedule

On macOS, install the job and check that `installed` and `loaded` are both true.

```bash
arxiv-digest schedule install --time 10:00
arxiv-digest schedule status
```

By default, launchd uses `schedule.time` in the machine's local time zone. The job runs the current Python interpreter with the CLI script (`src/cli.py` in a checkout) and the arguments `--config <config> run`. All three paths are absolute. Reinstall the job after moving the project, interpreter or configuration. Use `arxiv-digest schedule remove` to stop scheduled delivery.

The job does not run on installation. Check `last_run.json` and the logs in `~/.local/state/my-arxiv-digest/logs/` if the Mac was asleep at the scheduled time. Use `arxiv-digest run --date YYYY-MM-DD` to send a missed issue.

On Linux, use the absolute path of the installed command in crontab.

```cron
0 10 * * * /path/to/arxiv-digest run
```

The example sets `digest.send_empty = true` to send a short message on quiet days. The scheduled command makes one attempt. For manual retries, set `digest.empty_retry_attempts` to a positive number and use `run --retry-empty`. The default delay between retries is 30 minutes.

## State and deduplication

- `seen.json` records the reviewed candidate set after a successful send, including each paper's `version` and `updated` time. `collect` skips these papers by default but includes new versions.
- `sent.json` in an issue directory prevents duplicate delivery. Use `send --force` only to resend an existing selection. A fresh collection with `run --force` also includes previously reviewed papers.
- `selected.json` holds the automatic selection. You can edit it before running `render` or `send`.
- `last_run.json` is the latest `run` outcome, used by `status`.

Removing `seen.json` causes previously sent papers to reappear if they are still inside the lookback window. Keep it when troubleshooting a quiet digest.

## Troubleshooting

| Symptom | Check | Fix |
|---|---|---|
| `config not found` | `status` | `init`, then edit topics |
| HTTP 429/503 | stderr | Wait 5 minutes before trying again |
| HTTP 403 | stderr, `status` | Access denied. Today's issue falls back to RSS. Wait for the block to clear before retrying the API |
| `0` fetched | category spelling, `--date`, `--hours` | Retry on a day with a new listing |
| Relevant paper missing | `candidates.json` | Add its terminology to `keywords` and check `exclude` |
| Too many false positives | `candidates.md` | Add a specific `exclude` or lower `max_per_topic` |
| SMTP auth error | `status`, `setup-email --check` | Re-enter Mailjet key/secret and verify sender domain |
| No scheduled mail | `schedule status`, `last_run.json`, launchd logs | Check that the Mac is awake and the job is loaded |
| `empty` with a low fetched count | `issue.json` stats, current arXiv count | arXiv API may still be indexing. Wait for the next issue or rerun `collect --date YYYY-MM-DD` manually |
| Duplicate mail | `sent.json` | Check the date and omit `--force` |

When launchd is loaded but no mail arrives, read `last_run.json` and `logs/launchd.err.log`, then run `run --dry-run` manually with the same `--config`.

## Health checks

- `python3 -m unittest discover -s tests -v` passes.
- `status` shows `credentials: true` and `schedule.loaded: true`.
- `test-email` arrives and the digest HTML opens with working arXiv/PDF links.
- After a send, the issue directory contains `candidates.json`, `candidates.md`, `selected.json`, `digest.html`, `digest.txt`, and `sent.json`.

## Privacy

The collector queries `export.arxiv.org`, `rss.arxiv.org` and, for arXiv author IDs, `arxiv.org`. Scoring and rendering take place locally. The SMTP server receives the message, including abstracts and the configuration path in the footer.
