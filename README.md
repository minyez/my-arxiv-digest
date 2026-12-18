# my-arxiv-digest

`arxiv-digest` collects new arXiv submissions and revisions, ranks them by topic and author, and prepares a daily e-mail in HTML and plain text. Selection runs locally using only the Python standard library. It needs no LLM or API key for ranking.

## Installation

Use Python 3.11 or later. From the project root, install the command in your Python environment.

```bash
python3 -m pip install .
arxiv-digest --help
```

You can also run `python3 -m arxiv_digest` from the project root without installing anything. To run the checkout directly from any directory, link the executable into a directory on your `PATH`.

```bash
mkdir -p ~/.local/bin
ln -s "$PWD/arxiv_digest/cli.py" ~/.local/bin/arxiv-digest
```

## First run

If you already have `~/.config/my-arxiv-digest/config.toml`, start with `arxiv-digest status`. For a new installation, run `arxiv-digest init` to copy the [example configuration](arxiv_digest/config.example.toml) to that path. Edit the topics and arXiv categories in your copy.

```bash
arxiv-digest run --dry-run
```

This fetches papers and writes a preview without contacting SMTP. Open the reported `digest.html` or `digest.txt` and check the matches. The default issue directory is `~/.local/share/my-arxiv-digest/issues/YYYY-MM-DD/`.

## E-mail and scheduling

Set the SMTP server, verified sender and recipients in `[email]`. The example has an empty recipient list. The first command below stores the SMTP credentials separately, and the second checks their availability without sending mail.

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

## Tests

Run the offline suite from the project root.

```bash
python3 -m unittest discover -s tests -v
```
