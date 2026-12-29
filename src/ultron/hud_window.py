"""Native Windows window for the local Ultron HUD."""

from __future__ import annotations

import sys


def main() -> None:
    import webview

    url = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:5173/ultron?app=1"
    webview.create_window(
        "Ultron",
        url,
        width=1280,
        height=820,
        min_size=(800, 560),
        background_color="#080b10",
    )
    webview.start(gui="edgechromium", debug=False)


if __name__ == "__main__":
    main()
