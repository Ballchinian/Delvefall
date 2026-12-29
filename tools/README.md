# Running the tools

These are run by hand from the top of the repository. GitHub also runs `check_sync.py` and `check_size.py` on every push.

`DATABASE_URL` has to be set for everything except `check_sync.py`, `check_size.py`, `check_vectors.py`, `build_model_release.py` and `fetch_model.py`. **It is the live database**, so the last column of each table matters. `check_custom.py` and `check_rebuild_pages.py` can also read it from `.env`.

## Checks

| Command | What it answers | Writes to the database |
| --- | --- | --- |
| `python tools/check_sync.py` | do `model_service/` and `ingest/` still use the same prompt and library versions? | no |
| `python tools/check_size.py` | is any code file over 500 lines? | no |
| `python tools/check_vectors.py` | do these library versions still give the saved vectors? GitHub runs it on pull requests, with `--url` for the model service | no |
| `python tools/check_custom.py` | does /custom score a printed card as the daily update did? Needs `EMBED_URL`, the address of a model service running from `model_service/` | no |
| `python tools/check_embed_parity.py --model <folder>` | do these model weights still give the stored vectors? | no |
| `python tools/check_autotags.py` | do the tag chips on /custom follow the rule that was tested in `training/`? | no |
| `python tools/check_rebuild_pages.py` | would a rebuilt `lines` table change what card pages show? Add `--after-swap` once it is live | no |
| `python tools/show_chips.py --name "Shivan Dragon"` | which tag chips would a printed card get? | no |

All but `check_sync.py`, `check_size.py` and `check_vectors.py` test a random sample. `--seed` repeats the same one, and `--cards` or `--lines` sets its size.

If `check_custom.py` fails, run `check_embed_parity.py` next. It tells a change in the model or its libraries apart from a change in how text is cleaned.

## Publishing a model

1. `python tools/check_embed_parity.py --model <folder>`, because the next step cannot tell one set of weights from another.
2. `python tools/build_model_release.py --source <folder> --out <a folder outside the repository>` packs the weights for a GitHub release and writes `model_service/model_release.json`.
3. `python tools/check_vectors.py --save`, with `EMBED_MODEL_DIR` set to the fetched release, saves the vectors GitHub compares with. Until then its checks fail.

The folder is the Hugging Face download, under `~/.cache/huggingface/hub/`. To fetch a published release, run `python model_service/fetch_model.py --dest <a new folder>`. It refuses a folder that holds anything else.

## Loading new tag chips

After retraining the chips, which [training/README.md](../training/README.md) covers, or after changing a verdict in `training/exams/make_tagreview.md`:

| Command | What it does | Writes to the database |
| --- | --- | --- |
| `python tools/load_tag_probe.py --dry-run` | says what would be loaded | no |
| `python tools/load_tag_probe.py` | replaces the chips' data in one go | **yes** |

## Rebuilding the lines table

Each step refuses to start while a daily update is running.

| Command | What it does | Writes to the database |
| --- | --- | --- |
| `python -m ingest.rebuild_lines` | builds `lines_new` beside the live table and checks it | **yes** |
| `python -m ingest.rebuild_lines --check` | checks an existing `lines_new` again | **yes**, the result |
| `python -m ingest.rebuild_lines --swap` | puts `lines_new` live and keeps the old one as `lines_old` | **yes** |
| `python -m ingest.rebuild_lines --rollback` | puts `lines_old` back | **yes** |
| `python -m ingest.rebuild_lines --drop-old` | deletes `lines_old`, after which there is no rollback | **yes** |
| `python -m ingest.rebuild_lines --discard` | deletes a `lines_new` that should not go live | **yes** |

Run `check_rebuild_pages.py` before `--swap`, and again with `--after-swap` before `--drop-old`.

## Running the daily update by hand

`python -m ingest.daily` runs every step in order, and **writes to the database**. One step can be run alone, such as `python -m ingest.tags`. The others are `update`, `decks`, `salt` and `attribute`.

The `update`, `tags` and `decks` steps refuse a download that is empty, or that would remove more than a tenth of what is stored. They keep the old data and try again the next night. If the drop is real, run that step once with `--accept-smaller`. An empty download is always refused.

The commands for training and testing the model are in [training/README.md](../training/README.md).
