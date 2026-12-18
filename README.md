# my-arxiv-digest

`arxiv-digest` collects new arXiv submissions and revisions, ranks them by topic and author, and prepares a daily e-mail in HTML and plain text. Selection runs locally using only the Python standard library. It needs no LLM or API key for ranking.

## Installation

Use Python 3.11 or later. From the project root, install the command in your Python environment.

```bash
python3 -m pip install .
arxiv-digest --help
```

You can also run the installed package with `python3 -m my_arxiv_digest`. To use the checkout without installing it, run `python3 -m src` from the project root or link the executable into a directory on your `PATH`.

```bash
mkdir -p ~/.local/bin
ln -s "$PWD/src/cli.py" ~/.local/bin/arxiv-digest
```

## First run

If you already have `~/.config/my-arxiv-digest/config.toml`, start with `arxiv-digest status`. For a new installation, run `arxiv-digest init` to copy the [bundled template](src/config.example.toml) to that path. Use the [configuration reference](#configuration-reference) to adjust the topics and arXiv categories in your copy.

By default, the digest is in English if the system language is English and in Chinese otherwise. To choose a language explicitly, set `language = "en"` or `language = "zh"` under `[digest]`. If an older configuration specifies `"zh"`, change it to `"auto"` to follow the system. Run `arxiv-digest status` to check the effective language.

```bash
arxiv-digest run --dry-run
```

This fetches papers and writes a preview without contacting SMTP. Open the reported `digest.html` or `digest.txt` and check the matches. The default issue directory is `~/.local/share/my-arxiv-digest/issues/YYYY-MM-DD/`.

In `digest.html`, click **Share** next to **HTML** to copy the authors, title, update date and arXiv link to your clipboard. The citation lists up to three authors in full. For longer lists, it gives the first author followed by “et al.” If arXiv omits the update date, the citation uses the publication date.

In e-mail, **Share** shows the citation for manual copying in clients that support expandable sections. If the browser blocks clipboard access, it selects the citation for you.

## E-mail and scheduling

Set the SMTP server, verified sender and recipients in `[email]`. The bundled template has an empty recipient list. The first command below stores the SMTP credentials separately, and the second checks their availability without sending mail.

```bash
arxiv-digest setup-email
arxiv-digest setup-email --check
```

Use `arxiv-digest test-email` to send a test message and `arxiv-digest run` to collect and send the daily issue. On macOS, the following commands schedule daily delivery at 10:00 local time and show whether launchd loaded the job.

```bash
arxiv-digest schedule install --time 10:00
arxiv-digest schedule status
```

The job records the absolute paths of the interpreter, script and configuration file. Repeat `schedule install` if you move any of them. See [Configuration and operations](docs/configuration.md) for cron, author filters, deduplication and troubleshooting.

## Reviewing an issue before sending

`arxiv-digest collect` writes the candidates and an automatic `selected.json`. Review `candidates.md` and edit `selected.json` to change the order, omit papers or add a short `tldr`. Then preview your edits.

```bash
arxiv-digest render
arxiv-digest send --dry-run
```

Use `arxiv-digest send` to deliver this selection. Both `collect` and `run` regenerate the automatic selection. See [Selection and delivery](docs/design.md) for the scoring rules.

## Configuration reference

Use `--config PATH` to select a TOML file. Otherwise the CLI uses the path in `ARXIV_DIGEST_CONFIG` if set, or `~/.config/my-arxiv-digest/config.toml`. The tables show the defaults for omitted fields and indicate where the [template copied by `init`](src/config.example.toml) overrides them.

### Example configuration

This example follows two astronomy topics and uses fictional names to illustrate an author rule. Save it as `example.toml` in an empty directory and run `arxiv-digest --config example.toml run --dry-run` there. The preview uses its own issue directory, state directory and author list.

```toml
watch_authors = ["Alice Example | category=astro-ph.EP | coauthor=Bob Example"]

[digest]
timezone = "UTC"
language = "en"
announce_hour = 8
window_hours = 48
min_score = 4
output_dir = "./preview/issues"
state_dir = "./preview/state"

[arxiv]
categories = ["astro-ph.EP", "astro-ph.SR"]

[follow]
file = "./preview/authors.txt"
topic_name = "Followed authors"

[[topics]]
name = "Exoplanet transits"
keywords = ["title:transit", "abstract:exoplanet", "light curve"]
exclude = ["title:transit time"]
categories = ["astro-ph.EP"]
min_score = 3

[[topics]]
name = "Stellar flares"
keywords = ['re:\bstellar flares?\b']
```

For the first topic, an abstract containing both `exoplanet` and `light curve` earns two points. If the primary category is `astro-ph.EP`, the extra point brings the score to the topic's threshold of three. A title containing `transit time` excludes the paper from this topic regardless of its score.

The second topic inherits the global threshold of four. Its regular expression matches both “stellar flare” and “stellar flares”. Either phrase in the title earns all four points.

The author rule applies independently of the topic scores. It matches papers by Alice Example only when Bob Example is a coauthor and the paper is listed in `astro-ph.EP`. If neither topic qualifies, a matching paper still appears under “Followed authors”.

### Collection and selection (`[digest]`)

| Field | Type | If omitted | Effect |
|---|---|---|---|
| `timezone` | string | `"Asia/Shanghai"` | Time zone for assigning issue dates and interpreting `announce_hour`. |
| `announce_hour` | integer | `10` | Hour from 0 to 23 at which the issue date advances. Before this hour, an undated run uses yesterday's date. |
| `window_hours` | integer | `36` | Hours to look back, from 1 to 336. The template uses `72`. Use `--hours` to override it for one collection. |
| `language` | string | `"auto"` | Set `"en"` or `"zh"` for the digest, candidate list and test e-mail. With [automatic detection](docs/configuration.md#digest-language), an English system selects English and all other systems select Chinese. |
| `min_score` | number | `3` | Minimum weighted score for a topic that omits its own threshold. |
| `max_candidates` | integer | `100` | Limit on matches retained in `candidates.json` after filtering out previously reviewed papers. The template uses `1000`. |
| `max_papers` | integer | `15` | Maximum number of papers in the automatic selection across all topics. The template uses `1000`. |
| `max_per_topic` | integer | `5` | Default limit for each topic during round-robin selection. The template uses `1000`. |
| `send_empty` | boolean | `false` | Send a short message if the final selection is empty. The template sets this to `true`. |
| `empty_retry_attempts` | integer | `2` | Extra collections after an empty selection with `run --retry-empty`. The template sets this to `0`. Dry runs skip retries. |
| `empty_retry_delay_minutes` | integer | `30` | Minutes between empty-result retries, with a minimum of one minute. |
| `output_dir` | path | `~/.local/share/my-arxiv-digest/issues` | Parent of the dated issue directories, including each issue's `sent.json` delivery record. |
| `state_dir` | path | `~/.local/state/my-arxiv-digest` | Stores `seen.json`, `last_run.json`, the author-page cache and logs. |

Write paths as quoted strings. The CLI expands `~` to your home directory and resolves relative paths from the working directory. To keep previews separate from daily issues, set both `output_dir` and `state_dir` in the preview configuration, since a dry run still writes files.

The collection window normally ends at the current time. With `--date YYYY-MM-DD`, it ends at `announce_hour` on that date or at the current time, whichever comes first. In the example above, an undated collection at 07:30 UTC looks back 48 hours from 07:30 and labels the issue with yesterday's date.

To shorten the e-mail while keeping a larger candidate list for review, lower `max_papers`. A successful send marks the **entire candidate list** as reviewed, including papers omitted from the e-mail.

### arXiv queries (`[arxiv]`)

| Field | Type | If omitted | Effect |
|---|---|---|---|
| `categories` | array of strings | Six categories listed below | Fetch papers in any of these categories. Supply at least one. The same list determines which RSS feeds are read for today's issue. |
| `max_results` | integer | `1000` | Maximum number of Atom results requested across all pages before scoring. Values below 1 are raised to 1. |
| `page_size` | integer | `200` | Results requested per Atom page, restricted to 1–1000. |
| `request_delay` | number | `3.0` | Seconds to wait between successive pages of the submission query. |

The default categories are `cond-mat.mtrl-sci`, `cond-mat.str-el`, `cond-mat.mes-hall`, `cond-mat.supr-con`, `physics.comp-ph` and `physics.chem-ph`. A custom array replaces this list. Add any new category you want to search here.

The Atom query requests the oldest submissions in the window first. If `stats.truncated` is true in `issue.json`, the newest submissions may be missing. Increase `max_results` or narrow the search window.

### Research topics (`[[topics]]`)

Define at least one `[[topics]]` block. When a paper qualifies for several topics, the program selects the one with the highest score. Ties follow the order of the blocks.

| Field | Type | If omitted | Effect |
|---|---|---|---|
| `name` | string | Required | Unique topic identifier in `selected.json`. The digest uses it as the section heading and translates the built-in headings for English readers. Reserve `follow.topic_name` for followed authors. |
| `description` | string | Empty | Text shown in the candidate list and e-mail. It has no effect on scoring. |
| `keywords` | string or array of strings | Required | At least one term. Each matching entry scores 4 points in the title or 1 point in the abstract alone. |
| `exclude` | array of strings | `[]` | A match excludes the paper from this topic before scoring. Other topics and global author rules still apply. |
| `authors` | array of strings | `[]` | Each matching author adds 5 points to this topic only. |
| `categories` | array of strings | `[]` | Add 1 point if the primary category is listed. This field only affects scoring. Set the search scope in `[arxiv]`. |
| `weight` | number | `1.0` | Multiply the sum of the keyword, author and category points by this factor, then round to two decimal places. |
| `min_score` | number | `digest.min_score` | Keep this topic if its weighted score reaches the threshold. |
| `max_per_topic` | integer | `digest.max_per_topic` | Limit this topic's queue after followed papers receive priority. A value of `0` removes this queue limit. |

The template sets `min_score` for every topic and `max_per_topic` for most of them. To apply a global value from `[digest]` to an existing topic, remove the corresponding field from that topic.

Plain terms match whole words regardless of case. Each keyword entry counts at most once. Spaces, hyphens and underscores are interchangeable, so entries that differ only in these separators can count the same phrase twice.

Use `title:` or `abstract:` to restrict a term to one field, or `re:` for a case-insensitive regular expression. The same prefixes work in `exclude`.

### Followed authors

Define `watch_authors` before the first TOML table header. This top-level field accepts an array of names or author rules and defaults to `[]`. The CLI merges these rules with those in `follow.file`, which is the only file that `arxiv-digest authors` edits.

You can restrict name matches by category or coauthor. If a rule specifies `arxiv_author` and the author's arXiv page is available, the CLI matches paper IDs from that page. See [Following authors](docs/configuration.md#following-authors) for the full rule syntax.

The following fields belong in `[follow]`.

| Field | Type | If omitted | Effect |
|---|---|---|---|
| `file` | path | `~/.config/my-arxiv-digest/authors.txt` | One author rule per line. A missing file contributes no rules. |
| `topic_name` | string | `"关注作者"` | Section for papers by followed authors that meet no regular topic threshold. The default heading appears as “Followed authors” in English. |
| `description` | string | In the digest language | Text under this heading explaining why the digest includes papers without keyword matches. A custom description appears as written. |
| `min_score` | number | `5.0` | Score assigned to papers in this section. Raising it changes their ranking score without excluding them. |
| `max_per_topic` | integer | `5` | Number of followed papers given priority across all topics. The same limit applies again to the remaining queue for `topic_name`. The template uses `1000`. |
| `author_cache_days` | integer | `1` | Days to reuse the result of an arXiv author-page lookup. Set `0` to refresh on every collection. |

A followed paper that qualifies for a regular topic stays in that topic. It gets a five-point ranking bonus unless the topic already counted an author match. The program selects followed papers first, then cycles through the remaining queues until it reaches `digest.max_papers` or runs out of papers.

### E-mail delivery (`[email]`)

**Setting `enabled = false` does not prevent delivery.** Use `run --dry-run`, `send --dry-run` or `test-email --dry-run` to preview a command without sending. To stop the installed macOS job, run `arxiv-digest schedule remove`.

| Field | Type | If omitted | Effect |
|---|---|---|---|
| `enabled` | boolean | `true` | Present in the template. The current CLI ignores this field. |
| `host` | string | `"in-v3.mailjet.com"` | Hostname of the SMTP server. |
| `port` | integer | `587` | SMTP port for the connection mode selected below. |
| `starttls` | boolean | `true` | Upgrade the SMTP connection to TLS before login when `ssl` is false. |
| `ssl` | boolean | `false` | Use TLS from the start of the connection. When true, this takes precedence over `starttls`. |
| `from` | string | `"arXiv Digest <digest@example.org>"` | Replace the placeholder with your verified sender address, optionally including a display name. |
| `to` | array of strings or string | `[]` | Recipient addresses. A single string may contain comma-separated addresses. A nonempty `--to` overrides this list for one command. |
| `subject_prefix` | string | `"arXiv Digest"` or `"arXiv 日报"` | Text before the issue date and paper count. The default follows the digest language, including the `"arXiv 日报"` value in older templates. |
| `username_env` | string | `"MAILJET_API_KEY"` | Name of the variable holding the SMTP username. |
| `password_env` | string | `"MAILJET_SECRET_KEY"` | Name of the variable holding the SMTP password. |
| `env_file` | path | `~/.config/my-arxiv-digest/env` | File of `KEY=value` pairs written by `setup-email` with mode 600. |
| `keychain_service` | string | `"my-arxiv-digest"` | macOS Keychain service for `setup-email --keychain`. An empty string disables Keychain lookup. |

Keep credential values out of `config.toml`. For each credential, the CLI checks the environment first, then `env_file`, then macOS Keychain. Use `arxiv-digest setup-email --check` to check availability without connecting to the SMTP server.

### Scheduled delivery (`[schedule]`)

| Field | Type | If omitted | Effect |
|---|---|---|---|
| `time` | string | `"10:00"` | Daily start time in the machine's local time zone, in 24-hour `HH:MM` format. The `--time` option overrides it for that installation. |

Run `arxiv-digest schedule install` after changing `time`. The scheduler uses the machine's clock, while `digest.announce_hour` determines the issue date in `digest.timezone`. The installed job calls `run` without `--retry-empty`, so it makes one collection attempt even if you configure retries.

## Tests

Run the offline suite from the project root.

```bash
python3 -m unittest discover -s tests -v
```
