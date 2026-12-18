# Selection and delivery

The collector reads arXiv metadata and scores each paper against the configured topics. You can inspect the matching terms in `candidates.md` and the complete records in `candidates.json`.

## Topic scores

A term in a topic's `exclude` list rules out that topic for the paper. For each remaining topic, the score is

```text
weight × (4 × title hits + abstract-only hits + 5 × matching topic authors + category bonus)
```

Each keyword entry contributes at most once. A keyword that appears in both fields counts as a title hit. The category bonus is one point when the primary arXiv category appears in that topic's own `categories` list.

The program rounds each score to two decimal places and compares it with the topic's `min_score`, which defaults to `digest.min_score`. With unit weight and a threshold of three, one title hit suffices. In the absence of author and category bonuses, a paper with hits only in the abstract needs three matching keyword entries.

The highest scoring qualifying topic determines the default section. Ties follow configuration order. A title containing “GW” can still refer to gravitational waves, so it helps to inspect the matched terms and refine the exclusions.

## Followed authors

The global author list can pick up papers that fall outside all configured topics. If no topic qualifies, the program assigns the paper to the section named by `follow.topic_name` and uses `follow.min_score` as its score. Otherwise the paper stays in its best topic and gets a five-point ranking bonus unless that topic already counted an author match.

A rule can identify an author by the paper IDs listed on an arXiv author page. If the page is unavailable, the program uses the author's name and any category or coauthor filters. See [Following authors](configuration.md#following-authors) for examples.

## Automatic and manual selection

The program ranks followed papers first, then sorts by decreasing score and publication time, with arXiv ID as the final tie breaker. When the number of matches exceeds `max_candidates`, it keeps followed papers and the highest ranking matches from each topic, then applies the overall limit.

Automatic selection gives followed papers priority and fills the remaining places by cycling through topic queues. The template uses high limits to retain most matches. Reduce `max_papers` and `max_per_topic` for a shorter issue.

For manual selection, edit the list in `selected.json` or supply it with `render --selection PATH`. A list of candidate IDs is sufficient.

```json
{"papers": ["2611.05339"]}
```

Each item can also be an object with an `id` and optional `topic`, `reason` and `tldr` fields. Use a configured topic name. The renderer groups papers by topic and preserves their order within each group.

## Delivery and local state

A successful SMTP send records the issue in `sent.json` and marks the entire candidate set as reviewed in `seen.json`. The daily run skips a sent issue. Later issues can include a new version of a previously reviewed paper when arXiv announces a replacement.

A preview with `run --dry-run` writes the issue files and updates `last_run.json`. It leaves the sent and reviewed records unchanged. Use `send --dry-run` to preview a manual selection without collecting again.

## Background

The topic profiles and candidate list draw on [mlilab/claude-skills-daily-papers](https://github.com/mlilab/claude-skills-daily-papers). Other design references include [AutoSci](https://github.com/PKU-DAIR/AutoSci) for separating selection from delivery and [hmyuuu's arXiv digest](https://github.com/hmyuuu/skills/tree/main/plugins/research-skills/skills/arxiv-digest) for fetching metadata with the standard library.
