#web/ ships copies of things that live elsewhere, because railway only deploys
#web/. they MUST stay identical: if clean_line drifts, the line picker silently
#stops matching page lines to their database rows. the check workflow runs this
#on every push. locally, from the repo root:
#    python tools/check_sync.py
#
#functions are compared by AST, so comments and blank lines do not count and
#behaviour does. the generated prefix_words files are compared byte for byte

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
    #for a value literal_eval cannot read, a compiled regex: the call and its
    #pattern compared as written
    for node in ast.parse(read(path)).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.dump(node.value)
    problems.append(path + " has no assignment " + name)
    return None


def same(what, a, b, where="between web/ and its source of truth"):
    if a is not None and b is not None and a != b:
        problems.append(what + " drifted " + where)


#every copy web/ carries lives in web/mirror.py. if a name moves out of there,
#this path has to move with it
MIRROR = "web/mirror.py"

#the helper and the keyword list are checked too: clean_line's own ast looks
#identical while either of those quietly says something different
same("clean_line", func_dump(MIRROR, "clean_line"), func_dump("common/cards.py", "clean_line"))
same("reminder_is_the_rule", func_dump(MIRROR, "reminder_is_the_rule"),
     func_dump("common/cards.py", "reminder_is_the_rule"))
#/custom reads typed text through this, so the three character floor and the
#face handling are the ingest's own. a floor that drifted would embed a line
#the table has no row for, or drop one it does
same("split_lines", func_dump(MIRROR, "split_lines"), func_dump("common/cards.py", "split_lines"))
same("REMINDER_KEYWORDS", assign_value(MIRROR, "REMINDER_KEYWORDS"),
     assign_value("common/cards.py", "REMINDER_KEYWORDS"))
#the two patterns reminder_is_the_rule reads, which its own ast only names
for pattern in ("_BARE_KEYWORD", "_DASH_COST"):
    same(pattern, assign_dump(MIRROR, pattern), assign_dump("common/cards.py", pattern))

#which column the vectors are read from. it gets interpolated into sql in both
#places, so the allowlist that keeps it safe has to say the same thing in both
same("embed_column", func_dump(MIRROR, "embed_column"),
     func_dump("ingest/attribute.py", "embed_column"),
     "between web/mirror.py and ingest/attribute.py")
same("EMBED_COLUMNS", assign_value(MIRROR, "EMBED_COLUMNS"),
     assign_value("ingest/attribute.py", "EMBED_COLUMNS"))

#/admin reads the live column type and says whether it matches. the thing it
#matches AGAINST has to be the ingest's own answer, or the page reports a
#rebuild owed against a type nothing declares
same("EMBED_TYPE", assign_value(MIRROR, "EMBED_TYPE"),
     assign_value("ingest/update.py", "EMBED_TYPE"),
     "between web/mirror.py and ingest/update.py")

#the generated scryfall word catalogs the cleaner leans on
if read("web/prefix_words.py") != read("common/prefix_words.py"):
    problems.append("prefix_words.py drifted between web/ and common/")

#the calibration seeds (the database's meta copy wins at runtime, but the
#seeds cover virgin databases and should agree too)
same("CALIBRATION seed", assign_value(MIRROR, "CALIBRATION"), assign_value("common/concept.py", "CALIBRATION"))
same("MECH_CALIBRATION seed", assign_value(MIRROR, "MECH_CALIBRATION"), assign_value("ingest/update.py", "MECH_CALIBRATION"))

#the prefix the model was trained with. the table was embedded through
#ingest/update.py's copy and a visitor's text goes through embed/app.py's, so a
#character between them is the difference between a match and noise
same("EMBED_PROMPT", assign_value("embed/app.py", "EMBED_PROMPT"),
     assign_value("ingest/update.py", "EMBED_PROMPT"),
     "between embed/app.py and ingest/update.py")

#update.yml installs the cpu torch wheel by hand before the requirements step,
#so the version is written down twice and only one of them is what the model
#card was measured against. a disagreement embeds new lines with a different
#torch than the table holds, and nothing anywhere says so
def pinned(path, package):
    for line in read(path).splitlines():
        line = line.split("#")[0].strip()
        if line.startswith(package + "=="):
            return line.split("==", 1)[1].strip()
    problems.append(path + " does not pin " + package)
    return None


def torch_installed_by(path):
    #the version on the line that installs the cpu wheel by hand
    for line in read(path).splitlines():
        if "download.pytorch.org" in line and "torch" in line:
            if "torch==" not in line:
                problems.append(path + " installs torch without a version")
                return None
            return line.split("torch==", 1)[1].split()[0]
    problems.append(path + " no longer installs the cpu torch wheel")
    return None


ingest_torch = pinned("ingest/requirements.txt", "torch")
#update.yml and the ingest image embed the daily new lines, the embed service's
#image embeds what a visitor types, and backfill.yml fills a trial column the
#site can switch to. all of them have to be the torch the table was embedded with
for path in (".github/workflows/update.yml", "ingest/Dockerfile", "embed/Dockerfile",
             ".github/workflows/backfill.yml"):
    same("the torch pin", torch_installed_by(path), ingest_torch,
         "between " + path + " and ingest/requirements.txt")

#the same text has to come out as the same vector on both sides, so the model's
#libraries are pinned alike in both
for package in ("sentence-transformers", "transformers", "tokenizers", "numpy"):
    same("the " + package + " pin", pinned("embed/requirements.txt", package),
         pinned("ingest/requirements.txt", package),
         "between embed/requirements.txt and ingest/requirements.txt")

#guarded on the file EXISTING, because finetune/ ships its scripts but not its
#data: a checkout without it has nothing to compare, which must not read as a
#failure
if os.path.exists(os.path.join(ROOT, "finetune", "exam_pairs.py")):
    for fn in ("line_weight", "mech_display"):
        same(fn, func_dump("finetune/exam_pairs.py", fn), func_dump(MIRROR, fn),
             "between finetune/exam_pairs.py and web/mirror.py")
else:
    #a missing folder is not a drift, so this passes. it does mean renaming
    #exam_pairs.py DISABLES the guard rather than failing loudly
    print("no finetune/ here, skipping the exam_pairs drift check")

if problems:
    for p in problems:
        print("DRIFT: " + p)
    sys.exit(1)
print("all web copies match their sources of truth")
