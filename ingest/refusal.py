import sys

#a real night loses well under 1%, measured over 60 of them
SMALLEST_SHARE = 0.9
ACCEPT_SMALLER = "--accept-smaller"


def refuse(conn, reason):
    print("refused, nothing changed: " + reason)
    conn.close()
    sys.exit(1)


def refuse_if_shrunken(conn, table, incoming):
    if not incoming:
        refuse(conn, "the download would leave " + table + " empty")
    stored = conn.execute("SELECT count(*) FROM " + table).fetchone()[0]
    if incoming < stored * SMALLEST_SHARE and ACCEPT_SMALLER not in sys.argv:
        refuse(conn, "the download would cut " + table + " from " + str(stored) + " rows to " + str(incoming)
               + ". if that is right, run this step by hand with " + ACCEPT_SMALLER)
