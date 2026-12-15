"""Per-flow randomized browser identity (User-Agent + client hints + Accept-Language).

Used by the pure-HTTP login / session / quota calls so different accounts do not
all present the exact same browser fingerprint.  Every profile is internally
consistent (UA, sec-ch-ua, platform, mobile flag).
"""
from __future__ import annotations

import random

_PROFILES = [
    {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
        "sec-ch-ua": '"Chromium";v="158", "Not.A/Brand";v="24", "Google Chrome";v="158"',
        "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Windows"',
    },
    {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36",
        "sec-ch-ua": '"Chromium";v="157", "Not.A/Brand";v="24", "Google Chrome";v="157"',
        "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Windows"',
    },
    {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36",
        "sec-ch-ua": '"Chromium";v="156", "Not.A/Brand";v="24", "Google Chrome";v="156"',
        "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Windows"',
    },
    {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36 Edg/158.0.0.0",
        "sec-ch-ua": '"Chromium";v="158", "Not.A/Brand";v="24", "Microsoft Edge";v="158"',
        "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Windows"',
    },
    {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
        "sec-ch-ua": '"Chromium";v="158", "Not.A/Brand";v="24", "Google Chrome";v="158"',
        "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"macOS"',
    },
    {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36",
        "sec-ch-ua": '"Chromium";v="157", "Not.A/Brand";v="24", "Google Chrome";v="157"',
        "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"macOS"',
    },
    {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
        "sec-ch-ua": '"Chromium";v="158", "Not.A/Brand";v="24", "Google Chrome";v="158"',
        "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Linux"',
    },
]

_LANGS = [
    "zh-CN,zh;q=0.9,en;q=0.8",
    "zh-CN,zh;q=0.9",
    "en-US,en;q=0.9",
    "en-GB,en;q=0.9",
    "ja-JP,ja;q=0.9,en;q=0.8",
]


def random_browser_headers() -> dict:
    """Return a coherent browser identity (UA + client hints + Accept-Language)."""
    p = random.choice(_PROFILES)
    h = dict(p)
    h["Accept-Language"] = random.choice(_LANGS)
    return h
