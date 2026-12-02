"""Start TaxChronos and open it in your default web browser.

    python run.py              # http://localhost:8000
    python run.py --port 8080
    python run.py --no-browser
"""
import argparse
import threading
import time
import urllib.request
import webbrowser

import uvicorn


def open_when_ready(url):
    for _ in range(60):
        try:
            urllib.request.urlopen(url, timeout=1)
            break
        except OSError:
            time.sleep(0.5)
    print(f"\n  TaxChronos is running: {url}\n  Press Ctrl+C to stop.\n")
    webbrowser.open(url)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--reload", action="store_true", help="restart when code changes")
    args = parser.parse_args()

    url = f"http://localhost:{args.port}"
    if not args.no_browser:
        threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()
    uvicorn.run("api.main:app", host="127.0.0.1", port=args.port, reload=args.reload)
