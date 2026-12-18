"""Offline checks for the command line, bundled configuration and launchd job."""

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from arxiv_digest import cli


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"]}
        self.config = self.home / ".config/my-arxiv-digest/config.toml"

    def invoke(self, *args):
        return subprocess.run(
            [sys.executable, "-I", "-S", str(cli.CLI_PATH), *args],
            cwd=self.home, env=self.env, text=True, capture_output=True,
        )

    def test_init_from_another_directory(self):
        result = self.invoke("init")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(json.loads(result.stdout)["config"]), self.config)
        self.assertEqual(self.config.read_bytes(), cli.EXAMPLE_CONFIG.read_bytes())
        example = tomllib.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(example["email"]["to"], [])
        self.assertIn("watch_authors", example)
        self.config.write_text("# custom settings\n", encoding="utf-8")
        self.assertEqual(self.invoke("init").returncode, 2)
        self.assertEqual(self.config.read_text(encoding="utf-8"), "# custom settings\n")

    def test_dry_run_reuses_candidates_offline(self):
        init = self.invoke("init")
        self.assertEqual(init.returncode, 0, init.stderr)
        settings = json.loads(init.stdout)
        date = "2026-11-03"
        issue = Path(settings["output_dir"]) / date
        issue.mkdir()
        paper = {
            "id": "2611.05339", "title": "Example paper", "score": 4,
            "best_topic": settings["topics"][0],
            "links": {"abs": "https://arxiv.org/abs/2611.05339"},
        }
        (issue / "candidates.json").write_text(json.dumps([paper]), encoding="utf-8")
        run = self.invoke("run", "--date", date, "--reuse", "--dry-run")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["status"], "dry_run")
        for name in ("digest.html", "digest.txt"):
            self.assertIn("Example paper", (issue / name).read_text(encoding="utf-8"))
        self.assertFalse((issue / "sent.json").exists())
        self.assertFalse((Path(settings["state_dir"]) / "seen.json").exists())

    def test_schedule_uses_the_same_cli_and_config(self):
        init = self.invoke("init")
        self.assertEqual(init.returncode, 0, init.stderr)
        with mock.patch.dict(os.environ, self.env), mock.patch.object(sys, "platform", "darwin"):
            cfg, path = cli.load_config(str(self.config))
            with mock.patch.object(cli.subprocess, "run") as launchctl:
                launchctl.return_value.returncode = 0
                info = cli.install_schedule(cfg, path, "07:25")
        with Path(info["plist"]).open("rb") as handle:
            job = plistlib.load(handle)
        self.assertEqual(job["ProgramArguments"], [
            sys.executable, str(cli.CLI_PATH), "--config", str(self.config), "run",
        ])
        self.assertEqual(job["StartCalendarInterval"], {"Hour": 7, "Minute": 25})
        self.assertFalse(job["RunAtLoad"])
        # Exercise the stored command from launchd's working directory without sending.
        result = subprocess.run(
            [*job["ProgramArguments"][:-1], "authors", "list"],
            cwd=job["WorkingDirectory"], env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["followed_authors"], [])

    def test_message_uses_configured_sender_and_recipients(self):
        cfg = cli.default_config()
        cfg["email"].update({"from": "Digest <digest@example.net>", "to": ["reader@example.org"]})
        with (
            mock.patch.object(cli, "resolve_credentials", return_value=("user", "key")),
            mock.patch.object(cli.smtplib, "SMTP") as smtp,
        ):
            cli.send_email(cfg, "Issue", "Text", "<p>Text</p>")
        client = smtp.return_value.__enter__.return_value
        message = client.send_message.call_args.args[0]
        self.assertEqual(message["From"], cfg["email"]["from"])
        self.assertEqual(message["To"], "reader@example.org")
        self.assertTrue(message["Message-ID"].endswith("@example.net>"))
        self.assertEqual(message["X-Mailjet-TrackClick"], "0")
