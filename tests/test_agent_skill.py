"""The agent skill names only commands and options that joulepick has, and keeps to the limits of the skill format."""
import contextlib
import io
import json
import os
import re
import shlex
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from joulepick import cli  # noqa: E402

NAME = "pick-efficient-local-model"
SKILL = os.path.join(ROOT, "skills", NAME, "SKILL.md")


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def help_of(command):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = cli.main([command, "--help"])
        except SystemExit as stop:
            code = stop.code
    return code, out.getvalue()


def commands(text):
    """Every joulepick command line in the code blocks and between single backticks."""
    blocks = "".join(re.findall(r"^```sh\n(.*?)^```", text, re.M | re.S))
    lines = blocks.splitlines() + re.findall(r"`([^`\n]+)`", re.sub(r"^```.*?^```", "", text, flags=re.M | re.S))
    return [shlex.split(line)[1:] for line in lines if line.startswith("joulepick ")]


@unittest.skipUnless(os.path.exists(SKILL), "the skill is only in the repository")
class AgentSkill(unittest.TestCase):
    def setUp(self):
        self.text = read(SKILL)

    def test_every_command_and_option_exists(self):
        found = [words for words in commands(self.text) if words != ["--version"]]
        self.assertGreater(len(found), 6)
        for words in found:
            code, text = help_of(words[0])
            self.assertEqual(code, 0, "no such command: " + words[0])
            for word in words:
                if word.startswith("--"):
                    self.assertRegex(text, re.escape(word) + r"(?![\w-])", " ".join(words))

    def test_options_named_alone_exist(self):
        known = help_of("own-tasks")[1] + " --no-deps"          # --no-deps is an option of pip
        for option in re.findall(r"`(--[a-z-]+)", self.text):
            self.assertRegex(known, re.escape(option) + r"(?![\w-])")

    def test_the_example_tasks_say_what_is_right(self):
        tasks = [json.loads(line) for block in re.findall(r"^```json\n(.*?)^```", self.text, re.M | re.S)
                 for line in block.splitlines()]
        self.assertEqual(len({task["id"] for task in tasks}), 2)
        for task in tasks:
            self.assertRegex(task["reference"], task.get("pattern", "."))
        self.assertNotRegex("billing, bug or other", tasks[1]["pattern"])
        self.assertRegex("Billing.", tasks[1]["pattern"])
        self.assertNotRegex("not billing", tasks[1]["pattern"])
        for args in commands(self.text):
            if args[:1] == ["own-tasks"] and "--match" in args:
                self.assertEqual(args[args.index("--match") + 1], "regex")
                self.assertTrue(all(task.get("pattern") for task in tasks))

    def test_the_format(self):
        """https://agentskills.io/specification, and names that no agent refuses"""
        head = re.match(r"---\n(.*?)\n---\n", self.text, re.S).group(1)
        body = self.text[len(head) + 9:]
        fields = dict(re.findall(r"^([a-z-]+): *(.*)$", head, re.M))
        self.assertLessEqual(set(fields), {"name", "description", "license", "compatibility", "metadata"})
        self.assertEqual(fields["name"], NAME)
        self.assertRegex(NAME, r"^[a-z0-9]+(-[a-z0-9]+)*$")
        description = json.loads(fields["description"])
        self.assertLessEqual(len(description), 1024)
        self.assertNotRegex(description, "[<>]")
        self.assertLess(len(body.splitlines()), 500)
        self.assertLess(len(body.split()), 1500)
        self.assertNotRegex(body, r"\$\d|curl|wget|\| *(ba|z)?sh\b")

    def test_the_marketplace_file_and_the_guide_name_the_skill(self):
        market = json.loads(read(".claude-plugin", "marketplace.json"))
        plugin = market["plugins"][0]
        self.assertEqual(os.path.normpath(os.path.join(ROOT, plugin["source"], plugin["skills"][0], NAME, "SKILL.md")), SKILL)
        guide = read("docs", "agent-skill.md")
        self.assertIn("claude plugin install {}@{}".format(plugin["name"], market["name"]), guide)
        self.assertIn("--skill " + NAME, guide)


if __name__ == "__main__":
    unittest.main()
