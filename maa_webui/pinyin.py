"""A name's Chinese characters as pinyin, for the slug of a user added on the gateway's page (DESIGN 12.5). Run as a
short-lived child, `python -m maa_webui.pinyin`: pypinyin's tables take tens of megabytes, which the long-lived gateway
never loads. Reads the name from stdin and writes it to stdout, both UTF-8 whatever the locale, with every character
pypinyin can read as its syllable without tone (ü as v) and everything else as it was."""

from __future__ import annotations

import sys


def main() -> int:
    from pypinyin import lazy_pinyin

    text = sys.stdin.buffer.read().decode("utf-8")
    sys.stdout.buffer.write("".join(lazy_pinyin(text)).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
