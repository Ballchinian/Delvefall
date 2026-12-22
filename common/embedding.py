import os

#must match schema.sql, because a model swap builds the column from this
EMBED_TYPE = "halfvec(768)"

EMBED_COLUMNS = ("embedding", "embedding_v2")

EMBED_COL = os.environ.get("EMBED_COLUMN", "").strip() or "embedding"
#the value lands inside sql, so it is checked against a fixed list
if EMBED_COL not in EMBED_COLUMNS:
    raise ValueError("EMBED_COLUMN must be one of " + ", ".join(EMBED_COLUMNS))
