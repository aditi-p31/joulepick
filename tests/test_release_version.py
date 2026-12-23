"""The version is written in three files. A release must not go out with one of them left behind."""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# file: the line that names the version
PLACES = {
    "src/joulepick/__init__.py": r'^__version__ = "([^"]+)"$',
    "CITATION.cff": r'^version: "([^"]+)"$',
    "docs/reference.md": r"should print `joulepick ([^`]+)`",
}


def versions(root):
    found = {}
    for name, pattern in PLACES.items():
        with open(os.path.join(root, *name.split("/")), encoding="utf-8") as f:
            found[name] = re.findall(pattern, f.read(), re.M)
    return found


class ReleaseVersion(unittest.TestCase):
    def test_package_citation_and_readme_name_one_version(self):
        found = versions(ROOT)
        for name, values in found.items():
            self.assertEqual(len(values), 1, f"{name} must name the version once, found {values}")
        self.assertEqual(len({v[0] for v in found.values()}), 1, f"the version strings disagree: {found}")


if __name__ == "__main__":
    unittest.main()
