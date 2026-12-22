import ast
import os
import re

import numpy as np

from logic.uniqueness import UNIQUE_NOISE
from common.vectors import unit_rows
from conftest import ROOT, TEST_DB, needs_db


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


class TestAModelSwapRebuildsTheColumnSchemaSqlDeclares:
    def test_the_column_it_declares_is_the_one_a_swap_alters_to(self):
        #read and not imported, because embed_model.py imports psycopg
        embed_type = next(ast.literal_eval(node.value) for node in ast.parse(read("ingest", "embed_model.py")).body
                          if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "EMBED_TYPE")
        sql = read("common", "schema.sql")
        table = re.search(r"CREATE TABLE IF NOT EXISTS lines \((.*?)\n\);", sql, re.S).group(1)
        declared = re.search(r"^\s*embedding\s+(\S+)\s+NOT NULL", table, re.M).group(1)
        assert embed_type == declared

    def test_the_index_takes_its_operator_class_from_the_column(self):
        index = re.search(r"lines_embedding_hnsw ON lines USING hnsw \(embedding (\S+)\)", read("common", "schema.sql"))
        assert index.group(1) == "%s_cosine_ops"


class TestAHalfPrecisionRowIsUnitLengthAgain:
    def test_a_line_printed_on_two_cards_still_ties_at_zero(self):
        #the same text twice, so the dot product is a row with itself
        rng = np.random.default_rng(7)
        v = rng.standard_normal((500, 768)).astype(np.float32)
        v /= np.linalg.norm(v, axis=1, keepdims=True)
        rows = unit_rows(v.astype(np.float16))
        assert (1 - (rows * rows).sum(axis=1)).max() < UNIQUE_NOISE


@needs_db
class TestTheUniquenessPassReadsTheColumnAsStored:
    def test_two_cards_printing_the_same_line_tie_at_zero(self):
        #temp tables hide cards and lines, so the shared rows are left alone
        import psycopg
        from pgvector.psycopg import register_vector
        from ingest import line_scores

        rng = np.random.default_rng(3)
        shared, other = rng.standard_normal((2, 768)).astype(np.float32)
        shared /= np.linalg.norm(shared)
        other /= np.linalg.norm(other)
        #or this passes with nothing renormalised
        assert abs(1 - (shared.astype(np.float16).astype(np.float32) ** 2).sum()) > UNIQUE_NOISE

        twin_a = "00000000-0000-4000-8000-00000000aa01"
        twin_b = "00000000-0000-4000-8000-00000000aa02"
        loner = "00000000-0000-4000-8000-00000000aa03"
        with psycopg.connect(TEST_DB) as conn:
            register_vector(conn)
            conn.execute("CREATE TEMP TABLE cards (oracle_id uuid PRIMARY KEY, uniqueness real, unique_line text)")
            conn.execute("CREATE TEMP TABLE lines (LIKE public.lines INCLUDING DEFAULTS)")
            for oid, text, vec in ((twin_a, "Flying", shared), (twin_b, "Flying", shared), (loner, "Banding", other)):
                conn.execute("INSERT INTO cards (oracle_id) VALUES (%s)", (oid,))
                conn.execute("INSERT INTO lines (oracle_id, line_text, embedding) VALUES (%s, %s, %s)", (oid, text, vec))
            line_scores.recompute_uniqueness(conn)
            scores = dict(conn.execute("SELECT oracle_id::text, uniqueness FROM cards").fetchall())
        assert scores[twin_a] < UNIQUE_NOISE
        assert scores[twin_b] < UNIQUE_NOISE
