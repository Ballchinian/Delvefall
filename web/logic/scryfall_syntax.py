import re

from logic.currency import price_col


FQ_TOKEN = re.compile(r"""
    (?P<paren>[()])
  | (?P<kw>and|or)(?=[\s()]|$)
  | (?P<neg>-)
  | (?P<cfield>usd|eur|gbp|price|salt|mv|cmc)\s*(?P<op>>=|<=|=|>|<)\s*(?P<num>\d+(?:\.\d+)?)
  | (?P<key>[a-z]+):(?:"(?P<qval>[^"]*)"|(?P<val>[^\s()]+))
  | (?P<junk>[^\s()]+)
""", re.IGNORECASE | re.VERBOSE)


def fq_term(key, value):
    key = key.lower()
    if key in ("o", "oracle"):
        return "c.oracle_text ILIKE %s", ["%" + value + "%"]
    if key in ("t", "type"):
        return "c.type_line ILIKE %s", ["%" + value + "%"]
    if key == "id":
        letters = "".join(ch for ch in value.upper() if ch in "WUBRG")
        if letters:
            return "c.color_identity ~ %s", ["^[" + letters + "]*$"]
        if "C" in value.upper():
            return "c.color_identity = ''", []
        return None
    if key in ("is", "layout"):
        v = value.lower()
        if v == "dfc":
            return "c.layout IN ('transform', 'modal_dfc', 'meld')", []
        if v in ("mdfc", "modal"):
            return "c.layout = 'modal_dfc'", []
        if v == "gamechanger":
            return "c.game_changer = true", []
        #scryfall sends battles as transform cards and tokens are never stored, so neither is listed
        if v in ("normal", "split", "flip", "transform", "modal_dfc", "meld",
                 "leveler", "class", "case", "saga", "adventure", "mutate",
                 "prototype", "prepare"):
            return "c.layout = %s", [v]
        return None
    if key in ("f", "format", "legal", "banned"):
        if value.lower() in ("commander", "edh"):
            return "c.legal_commander = " + ("false" if key == "banned" else "true"), []
        return None
    if key in ("otag", "tag", "oracletag", "function"):
        #scryfall tags the leaves, so otag:removal has to walk down the tree
        return ("""EXISTS (SELECT 1 FROM card_tags ct WHERE ct.oracle_id = c.oracle_id AND ct.tag IN (
                     WITH RECURSIVE fam AS (
                         SELECT tag FROM tags WHERE tag = %s
                         UNION
                         SELECT t.tag FROM tags t JOIN fam f ON f.tag = ANY(t.parents)
                     ) SELECT tag FROM fam))""", [value.lower()])
    return None


def fq_tokens(fq, currency):
    columns = {"usd": "c.price_usd", "eur": "c.price_eur", "gbp": price_col("gbp"),
               "price": price_col(currency), "salt": "c.salt"}
    tokens = []
    for m in FQ_TOKEN.finditer(fq or ""):
        if m["paren"]:
            tokens.append((m["paren"], None))
        elif m["kw"]:
            tokens.append((m["kw"].lower(), None))
        elif m["neg"]:
            tokens.append(("-", None))
        elif m["cfield"]:
            col = columns.get(m["cfield"].lower(), "c.cmc")
            tokens.append(("term", (col + " " + m["op"] + " %s", [float(m["num"])])))
        elif m["key"]:
            value = m["qval"] if m["qval"] is not None else m["val"]
            tokens.append(("term", fq_term(m["key"], value)))
    return tokens


def join_terms(terms, word):
    return word.join(sql for sql, _ in terms), [p for _, params in terms for p in params]


def in_brackets(term):
    return "(" + term[0] + ")", term[1]


#skips what it cannot read, so a typo never breaks the search
class FqParser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def done(self):
        return self.pos >= len(self.tokens)

    def peek(self):
        return None if self.done() else self.tokens[self.pos][0]

    def take(self):
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def parse_unary(self):
        #a trailing "-" asks for a term past the end
        if self.done():
            return None
        kind, term = self.take()
        if kind == "-":
            inner = self.parse_unary()
            return ("NOT (" + inner[0] + ")", inner[1]) if inner else None
        if kind == "(":
            inner = self.parse_or()
            if self.peek() == ")":
                self.take()
            return in_brackets(inner) if inner else None
        return term

    def parse_and(self):
        terms = []
        while self.peek() not in (None, ")", "or"):
            if self.peek() == "and":
                self.take()
                continue
            terms.append(self.parse_unary())
        terms = [t for t in terms if t]
        return join_terms(terms, " AND ") if terms else None

    def parse_or(self):
        terms = [self.parse_and()]
        while self.peek() == "or":
            self.take()
            terms.append(self.parse_and())
        terms = [t for t in terms if t]
        if len(terms) > 1:
            return join_terms([in_brackets(t) for t in terms], " OR ")
        return terms[0] if terms else None

    def parse_all(self):
        terms = []
        while not self.done():
            term = self.parse_or()
            if term:
                terms.append(term)
            elif not self.done():
                self.take()
        return terms


def compile_fq(fq, currency="usd"):
    terms = FqParser(fq_tokens(fq, currency)).parse_all()
    if not terms:
        return None, []
    return join_terms([in_brackets(t) for t in terms], " AND ")
