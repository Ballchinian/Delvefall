import gzip
import importlib
import json
import lzma
import urllib.parse
import uuid

import pytest

from conftest import TEST_DB

SCHEMA = "nightly_check"
IN_SCHEMA = (TEST_DB + ("&" if "?" in TEST_DB else "?") + "options=" +
             urllib.parse.quote("-c search_path=" + SCHEMA + ",public"))

SCRYFALL = "https://api.scryfall.com/bulk-data"
DATA = "https://data.scryfall.io/"
TAG_FILE = DATA + "oracle-tags.jsonl.gz"
MTGJSON = "https://mtgjson.com/api/v5/"


class Answer:
    def __init__(self, status, body=b""):
        self.status_code = status
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        import requests
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return json.loads(self.body)

    def iter_content(self, chunk_size):
        yield self.body


class Night:
    def __init__(self, conn):
        self.conn = conn
        self.pages = {}
        self.broken = {}
        self.asked = []

    def card(self, name):
        oid = str(uuid.uuid4())
        self.conn.execute("INSERT INTO cards (oracle_id, name, text_hash) VALUES (%s, %s, '')", (oid, name))
        return oid

    def rows(self, sql, *args):
        return self.conn.execute(sql, args).fetchall()

    def page(self, url, body=b"", status=200):
        self.pages[url] = Answer(status, body if isinstance(body, bytes) else json.dumps(body).encode())

    def serve_salt(self, version, cards):
        self.page(MTGJSON + "Meta.json", {"data": {"version": version}})
        self.page(MTGJSON + "AtomicCards.json.xz", lzma.compress(json.dumps({"data": cards}).encode()))

    def serve_decks(self, version, decks):
        self.page(MTGJSON + "DeckList.json", {"meta": {"version": version}, "data": [
            {"fileName": name, "name": d["name"], "type": d["type"]} for name, d in decks.items()]})
        for name, d in decks.items():
            self.page(MTGJSON + "decks/" + name + ".json", {"data": d})

    def serve_cards(self, updated_at, cards):
        body = gzip.compress("\n".join(json.dumps(c) for c in cards).encode())
        kinds = ("oracle_cards", "default_cards")
        self.page(SCRYFALL, {"data": [{"type": kind, "updated_at": updated_at,
                                       "jsonl_download_uri": DATA + kind} for kind in kinds]})
        for kind in kinds:
            self.page(DATA + kind, body)

    def serve_tags(self, updated_at, tags):
        self.page(SCRYFALL, {"data": [{"type": "oracle_tags", "updated_at": updated_at,
                                       "jsonl_download_uri": TAG_FILE}]})
        self.page(TAG_FILE, gzip.compress("\n".join(json.dumps(t) for t in tags).encode()))

    def fail(self, url, times=None, status=500):
        self.broken[url] = [times, status]

    def answer(self, url):
        self.asked.append(url)
        left = self.broken.get(url)
        if left and left[0] != 0:
            if left[0] is not None:
                left[0] -= 1
            return Answer(left[1])
        if url not in self.pages:
            raise AssertionError("a step asked for " + url + ", which this test does not serve")
        return self.pages[url]

    def run(self, step):
        module = importlib.import_module("ingest." + step)
        opened = []
        real = module.open_database

        def opening():
            opened.append(real())
            return opened[-1]

        module.open_database = opening
        try:
            module.main()
        finally:
            module.open_database = real
            #a real run ends its process, which lets go of the lock
            for conn in opened:
                conn.close()


@pytest.fixture
def night(monkeypatch, tmp_path):
    if not TEST_DB:
        pytest.skip("needs TEST_DATABASE_URL")
    import psycopg
    import requests
    from ingest import start

    admin = psycopg.connect(TEST_DB, autocommit=True)
    admin.execute("DROP SCHEMA IF EXISTS " + SCHEMA + " CASCADE")
    admin.execute("CREATE SCHEMA " + SCHEMA)
    monkeypatch.setenv("DATABASE_URL", IN_SCHEMA)
    #the steps save their downloads where they run
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    start.open_database().close()
    conn = psycopg.connect(IN_SCHEMA, autocommit=True)
    n = Night(conn)
    monkeypatch.setattr(requests, "get", lambda url, **kwargs: n.answer(url))
    monkeypatch.setattr(requests.Session, "get", lambda self, url, **kwargs: n.answer(url))
    monkeypatch.setattr(requests.Session, "head", lambda self, url, **kwargs: n.answer(url))
    yield n
    conn.close()
    admin.execute("DROP SCHEMA IF EXISTS " + SCHEMA + " CASCADE")
    admin.close()
