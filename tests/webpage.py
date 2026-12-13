"""The drawing page is index.html plus its own script app.js (kept separate so the CSP can say script-src 'self'). Tests that look for
page behaviour read both."""
import os

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


def page_source():
    return "\n".join(open(os.path.join(WEB, name), encoding="utf-8").read() for name in ("index.html", "app.js"))
