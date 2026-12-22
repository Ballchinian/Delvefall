#by ast, so comments and blank lines do not count

import ast
import sys
import os

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
problems = []


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def func_dump(path, name):
    for node in ast.walk(ast.parse(read(path))):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.dump(node)
    problems.append(path + " has no function " + name)
    return None


def assign_value(path, name):
    for node in ast.parse(read(path)).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    problems.append(path + " has no assignment " + name)
    return None


def assign_dump(path, name):
    #literal_eval cannot read a compiled regex
    for node in ast.parse(read(path)).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.dump(node.value)
    problems.append(path + " has no assignment " + name)
    return None


def same(what, a, b, where="between web/ and its source of truth"):
    if a is not None and b is not None and a != b:
        problems.append(what + " drifted " + where)


MIRROR = "web/mirror.py"

#clean_line's ast does not show a change in these
same("clean_line", func_dump(MIRROR, "clean_line"), func_dump("common/cards.py", "clean_line"))
same("reminder_is_the_rule", func_dump(MIRROR, "reminder_is_the_rule"),
     func_dump("common/cards.py", "reminder_is_the_rule"))
same("split_lines", func_dump(MIRROR, "split_lines"), func_dump("common/cards.py", "split_lines"))
same("REMINDER_KEYWORDS", assign_value(MIRROR, "REMINDER_KEYWORDS"),
     assign_value("common/cards.py", "REMINDER_KEYWORDS"))
#reminder_is_the_rule's ast only names these
for pattern in ("_BARE_KEYWORD", "_DASH_COST"):
    same(pattern, assign_dump(MIRROR, pattern), assign_dump("common/cards.py", pattern))

same("embed_column", func_dump(MIRROR, "embed_column"),
     func_dump("ingest/attribute.py", "embed_column"),
     "between web/mirror.py and ingest/attribute.py")
same("EMBED_COLUMNS", assign_value(MIRROR, "EMBED_COLUMNS"),
     assign_value("ingest/attribute.py", "EMBED_COLUMNS"))

same("EMBED_TYPE", assign_value(MIRROR, "EMBED_TYPE"),
     assign_value("ingest/embed_model.py", "EMBED_TYPE"),
     "between web/mirror.py and ingest/embed_model.py")

if read("web/prefix_words.py") != read("common/prefix_words.py"):
    problems.append("prefix_words.py drifted between web/ and common/")

same("CALIBRATION seed", assign_value(MIRROR, "CALIBRATION"), assign_value("common/concept.py", "CALIBRATION"))
same("MECH_CALIBRATION seed", assign_value(MIRROR, "MECH_CALIBRATION"), assign_value("ingest/embed_model.py", "MECH_CALIBRATION"))

same("EMBED_PROMPT", assign_value("embed/app.py", "EMBED_PROMPT"),
     assign_value("ingest/embed_model.py", "EMBED_PROMPT"),
     "between embed/app.py and ingest/embed_model.py")

def pinned(path, package):
    for line in read(path).splitlines():
        line = line.split("#")[0].strip()
        if line.startswith(package + "=="):
            return line.split("==", 1)[1].strip()
    problems.append(path + " does not pin " + package)
    return None


def torch_installed_by(path):
    for line in read(path).splitlines():
        if "download.pytorch.org" in line and "torch" in line:
            if "torch==" not in line:
                problems.append(path + " installs torch without a version")
                return None
            return line.split("torch==", 1)[1].split()[0]
    problems.append(path + " no longer installs the cpu torch wheel")
    return None


ingest_torch = pinned("ingest/requirements.txt", "torch")
#every image that embeds has to use the table's torch
for path in ("ingest/Dockerfile", "embed/Dockerfile", ".github/workflows/backfill.yml"):
    same("the torch pin", torch_installed_by(path), ingest_torch,
         "between " + path + " and ingest/requirements.txt")

for package in ("sentence-transformers", "transformers", "tokenizers", "numpy"):
    same("the " + package + " pin", pinned("embed/requirements.txt", package),
         pinned("ingest/requirements.txt", package),
         "between embed/requirements.txt and ingest/requirements.txt")

#a checkout without training/ has nothing to compare
if os.path.exists(os.path.join(ROOT, "training", "exam_pairs.py")):
    for fn in ("line_weight", "mech_display"):
        same(fn, func_dump("training/exam_pairs.py", fn), func_dump(MIRROR, fn),
             "between training/exam_pairs.py and web/mirror.py")
else:
    #renaming exam_pairs.py switches this check off
    print("no training/ here, skipping the exam_pairs drift check")

if problems:
    for p in problems:
        print("DRIFT: " + p)
    sys.exit(1)
print("all web copies match their sources of truth")
