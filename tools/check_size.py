import os
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
LIMIT = 500
CODE = (".py", ".js", ".mjs", ".css", ".html")
GENERATED = {"common/prefix_words.py", "web/static/css/ethannewiss-ui.css"}

tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True,
                         check=True).stdout.splitlines()
too_long = []
for path in tracked:
    if path.endswith(CODE) and path not in GENERATED:
        with open(os.path.join(ROOT, path), encoding="utf-8") as f:
            lines = sum(1 for _ in f)
        if lines > LIMIT:
            too_long.append(f"{path} has {lines} lines, over the limit of {LIMIT}")

if too_long:
    print("\n".join(too_long))
    sys.exit(1)
print(f"no file is over {LIMIT} lines")
