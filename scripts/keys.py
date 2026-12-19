#!/usr/bin/env python3
"""Manage API keys on the key database: the sqlite file (KEYS_DB_PATH, default data/keys.db), or Postgres when KEYS_DATABASE_URL is set in
the environment (the same switch the server uses; the schema from db/postgres_schema.sql must exist). Works offline for sqlite.

  python scripts/keys.py create --credits 500 --label "acme" [--email a@b.co]   prints the new key ONCE; only its hash is stored
  python scripts/keys.py list                                                   id, prefix, label, credits, revoked (never a key)
  python scripts/keys.py add-credits KEY 100                                    KEY is the id or the 8 character prefix shown by list
  python scripts/keys.py revoke KEY
  python scripts/keys.py show-balance KEY
  python scripts/keys.py usage [KEY] [--last 20]                                per key totals (calls, plots) and the last N calls; never a key

--db PATH picks another database file (it sets KEYS_DB_PATH for this run).
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _resolve(store, ref):
    """The key id for an id or a unique display prefix, or exit with a message."""
    if ref.isdigit():
        rec = store.get(int(ref))
        if rec:
            return rec
    else:
        found = store.find_by_prefix(ref)
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            sys.exit(f"prefix {ref} matches {len(found)} keys, use the id")
    sys.exit(f"no such key: {ref}")


def _positive(text):
    n = int(text)
    if n <= 0:
        raise argparse.ArgumentTypeError("must be a positive whole number")
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description="Manage API keys with prepaid credits.")
    ap.add_argument("--db", help="path of the key database (default: KEYS_DB_PATH or data/keys.db)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="make a key and print it once")
    c.add_argument("--credits", type=int, required=True)
    c.add_argument("--label", required=True)
    c.add_argument("--email", default="")
    sub.add_parser("list", help="list keys (never prints a key)")
    a = sub.add_parser("add-credits")
    a.add_argument("key")
    a.add_argument("credits", type=_positive)
    r = sub.add_parser("revoke")
    r.add_argument("key")
    b = sub.add_parser("show-balance")
    b.add_argument("key")
    u = sub.add_parser("usage", help="per key totals and the last calls (never prints a key)")
    u.add_argument("key", nargs="?", help="only this key (id or prefix)")
    u.add_argument("--last", type=_positive, default=20, help="how many recent calls to show (default 20)")
    args = ap.parse_args(argv)
    if args.db:
        os.environ["KEYS_DB_PATH"] = args.db

    from deforestation_engine import keys

    store = keys.store()
    if args.cmd == "create":
        if args.credits < 0:
            sys.exit("--credits must not be negative")
        plain = keys.new_plaintext_key()
        rec = store.create_key(keys.hash_key(plain), keys.display_prefix(plain), args.label, args.email, args.credits)
        print(f"id {rec.id}  prefix {rec.prefix}  credits {rec.credits_remaining}")
        print(f"key {plain}")
        print("This is the only time the key is shown. It is not stored, only its hash.")
    elif args.cmd == "list":
        print(f"{'id':>4}  {'prefix':<8}  {'credits':>8}  {'revoked':<7}  {'created':<20}  label")
        for k in store.list_keys():
            print(f"{k.id:>4}  {k.prefix:<8}  {k.credits_remaining:>8}  {'yes' if k.revoked else 'no':<7}  {k.created_at:<20}  {k.label}")
    elif args.cmd == "add-credits":
        rec = _resolve(store, args.key)
        print(f"id {rec.id}  credits {store.add_credits(rec.id, args.credits)}")
    elif args.cmd == "revoke":
        rec = _resolve(store, args.key)
        store.revoke(rec.id)
        print(f"id {rec.id}  revoked")
    elif args.cmd == "show-balance":
        rec = _resolve(store, args.key)
        print(f"id {rec.id}  prefix {rec.prefix}  credits {rec.credits_remaining}  revoked {'yes' if rec.revoked else 'no'}")
    elif args.cmd == "usage":
        only = _resolve(store, args.key).id if args.key else None
        prefixes = {k.id: k.prefix for k in store.list_keys()}
        totals = [t for t in store.usage_totals() if only is None or t["key_id"] == only]
        print(f"{'id':>4}  {'prefix':<8}  {'calls':>6}  {'plots':>7}  last used")
        for t in totals:
            print(f"{t['key_id']:>4}  {prefixes.get(t['key_id'], '?'):<8}  {t['calls']:>6}  {t['plots']:>7}  {t['last_used']}")
        if not totals:
            print("(no usage recorded)")
        print(f"\nlast {args.last} calls, newest first:")
        print(f"{'id':>4}  {'prefix':<8}  {'plots':>5}  {'when':<20}  endpoint")
        for c in store.usage_recent(only, args.last):
            print(f"{c['key_id']:>4}  {prefixes.get(c['key_id'], '?'):<8}  {c['plots']:>5}  {c['created_at']:<20}  {c['endpoint']}")


if __name__ == "__main__":
    main()
