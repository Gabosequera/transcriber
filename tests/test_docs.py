"""Los enlaces de la documentación llevan a algo que existe, también en el ZIP del Mac."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOT_IN_THE_MAC_ZIP = ("INSTALL-WINDOWS.md", "tests/", ".github/")


def prose(path):
    """El texto sin los bloques de código."""
    return re.sub(r"^```.*?^```", "", path.read_text(encoding="utf-8"), flags=re.M | re.S)


def anchors(path):
    titles = re.findall(r"^#{1,6} +(.+?) *$", prose(path), re.M)
    plain = (re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", title).lower() for title in titles)
    return {"".join(c for c in title if c.isalnum() or c in " -_").replace(" ", "-") for title in plain}


class DocsTests(unittest.TestCase):
    def test_every_link_leads_somewhere(self):
        for page in (ROOT / "README.md", ROOT / "INSTALL-MACOS.md", *sorted((ROOT / "docs").glob("*.md"))):
            for link in re.findall(r"\]\(([^)\s]+)\)", prose(page)):
                if re.match(r"[a-z]+:", link):
                    continue
                with self.subTest(page=page.name, link=link):
                    name, _, anchor = link.partition("#")
                    target = (page.parent / name).resolve() if name else page
                    self.assertTrue(target.exists())
                    self.assertFalse(target.relative_to(ROOT).as_posix().startswith(NOT_IN_THE_MAC_ZIP))
                    if anchor and target.suffix == ".md":
                        self.assertIn(anchor, anchors(target))


if __name__ == "__main__":
    unittest.main()
