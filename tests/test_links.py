"""The links of 设置 → 关于 and of 软件更新 (maa_webui/links.py, DESIGN 11): https only, this project's from the same
repository as the release check, and the files named in each language exist in the repository."""

from __future__ import annotations

import json
import unittest
import warnings
from urllib.parse import urlsplit

from support import REPO_DIR, TempDirMixin

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui import __version__
from maa_webui.app import create_app
from maa_webui.links import LOCALIZED_FILES, RELEASE_REPO, about
from maa_webui.settings import DEFAULT_RELEASE_URL, Settings


def urls(doc: dict) -> list[str]:
    found = []
    for link in doc["project"] + doc["maa"]:
        found += list(link["url"].values()) if isinstance(link["url"], dict) else [link["url"]]
    return found + list(doc["changelog"].values())


class LinksTest(TempDirMixin, unittest.TestCase):
    def test_https_and_the_release_checks_repository(self) -> None:
        doc = about()
        self.assertEqual(doc["version"], __version__)
        for url in urls(doc):
            with self.subTest(url=url):
                parts = urlsplit(url)
                self.assertEqual(parts.scheme, "https")
                self.assertTrue(parts.netloc and not parts.query and not parts.fragment)
        self.assertIn(f"/repos/{RELEASE_REPO}/", DEFAULT_RELEASE_URL)
        self.assertEqual(Settings.from_env({}).release_repo, RELEASE_REPO)
        project = {link["key"]: link["url"] for link in doc["project"]}
        self.assertEqual(project["source"], f"https://github.com/{RELEASE_REPO}")
        self.assertEqual((project["changelog"], doc["changelog"]["webui"]), (f"https://github.com/{RELEASE_REPO}/releases",) * 2)
        self.assertEqual(doc["changelog"]["maa"], "https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases")
        self.assertEqual([link["key"] for link in doc["project"]], ["source", "changelog", "issues", "features", "devices"])
        self.assertEqual([link["key"] for link in doc["maa"]], ["maa_site", "maa_docs", "maa_github", "maa_cli_github"])
        # A fork's page links to the fork.
        self.assertEqual(about("someone/fork")["changelog"]["webui"], "https://github.com/someone/fork/releases")

    def test_each_language_names_a_file_of_the_repository(self) -> None:
        project = {link["key"]: link["url"] for link in about()["project"]}
        for key, files in LOCALIZED_FILES.items():
            self.assertEqual(set(project[key]), {"zh", "en"})
            for lang, path in zip(("zh", "en"), files, strict=True):
                with self.subTest(key=key, lang=lang):
                    self.assertTrue((REPO_DIR / path).is_file(), path)
                    self.assertTrue(project[key][lang].endswith(f"/blob/main/{path}"))

    def test_every_label_has_a_text(self) -> None:
        for lang in ("zh", "en"):
            strings = json.loads((REPO_DIR / "maa_webui" / "catalog" / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
            doc = about()
            for link in doc["project"] + doc["maa"]:
                self.assertTrue(strings.get(f"about.link.{link['key']}"), f"{lang}: about.link.{link['key']}")

    def test_route(self) -> None:
        self.make_tmp()
        with TestClient(create_app(self.make_settings()), base_url="http://127.0.0.1:3001") as client:
            self.assertEqual(client.get("/api/about").json(), about())  # built in code, no release URL: this repository


if __name__ == "__main__":
    unittest.main()
