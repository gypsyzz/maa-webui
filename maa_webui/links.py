"""The addresses the page links to (DESIGN 11): 设置 → 关于 and the 更新日志 links of 软件更新, all in this one place. The
page only shows them; nothing here or in the page contacts them. The repository is the one the release check asks about
(DESIGN 13): RELEASE_REPO, or a fork's own from MAA_WEBUI_RELEASE_URL."""

from __future__ import annotations

from typing import Any

from . import __version__

# The web UI's repository on GitHub: its releases (settings.DEFAULT_RELEASE_URL) and the links below.
RELEASE_REPO = "gypsyzz/maa-webui"
GITHUB = "https://github.com"
MAA_REPO = f"{GITHUB}/MaaAssistantArknights/MaaAssistantArknights"
MAA_CLI_REPO = f"{GITHUB}/MaaAssistantArknights/maa-cli"
# The files of this repository that a link names in the page's language: (zh, en), paths in the repository.
LOCALIZED_FILES = {"features": ("FEATURES.md", "FEATURES.en.md"), "devices": ("docs/DEVICES.md", "docs/DEVICES.en.md")}


def about(repo: str = RELEASE_REPO) -> dict[str, Any]:
    """GET /api/about: the version, the two groups of links of 关于 and the 更新日志 of each part of 软件更新. A link that
    depends on the page's language has `{"zh": …, "en": …}` as its URL. MAA's own support channels are left out, so
    that problems of this web UI do not land there."""
    base = f"{GITHUB}/{repo or RELEASE_REPO}"

    def localized(key: str) -> dict[str, str]:
        zh, en = LOCALIZED_FILES[key]
        return {"zh": f"{base}/blob/main/{zh}", "en": f"{base}/blob/main/{en}"}

    return {
        "version": __version__,
        "project": [
            {"key": "source", "url": base},
            {"key": "changelog", "url": f"{base}/releases"},
            {"key": "issues", "url": f"{base}/issues"},
            {"key": "features", "url": localized("features")},
            {"key": "devices", "url": localized("devices")},
        ],
        "maa": [
            {"key": "maa_site", "url": "https://maa.plus"},
            {"key": "maa_docs", "url": "https://docs.maa.plus"},
            {"key": "maa_github", "url": MAA_REPO},
            {"key": "maa_cli_github", "url": MAA_CLI_REPO},
        ],
        "changelog": {"maa": f"{MAA_REPO}/releases", "webui": f"{base}/releases"},
    }
