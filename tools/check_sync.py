#model_service/ is built on its own, so it cannot import from common/ and holds copies

import ast
import sys
import os

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
problems = []


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def assign_value(path, name):
    for node in ast.parse(read(path)).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    problems.append(path + " has no assignment " + name)
    return None


def same(what, a, b, where):
    if a is not None and b is not None and a != b:
        problems.append(what + " drifted " + where)


same("EMBED_PROMPT", assign_value("model_service/app.py", "EMBED_PROMPT"),
     assign_value("ingest/embed_model.py", "EMBED_PROMPT"),
     "between model_service/app.py and ingest/embed_model.py")

def pinned(path, package):
    for line in read(path).splitlines():
        line = line.split("#")[0].strip()
        if line.startswith(package + "=="):
            return line.split("==", 1)[1].strip()
    problems.append(path + " does not pin " + package)
    return None


for package in ("sentence-transformers", "transformers", "tokenizers", "torch", "numpy"):
    same("the " + package + " pin", pinned("model_service/requirements.txt", package),
         pinned("ingest/requirements.txt", package),
         "between model_service/requirements.txt and ingest/requirements.txt")

if problems:
    for p in problems:
        print("DRIFT: " + p)
    sys.exit(1)
print("model_service/ and every version pin match ingest/")
