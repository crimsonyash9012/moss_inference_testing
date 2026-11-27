"""Create the seeded QA indexes (qa-main, qa-alt) in Moss from data/fixtures.json, then verify them.

Usage (credentials from the environment, e.g. `set -a; source .env; set +a`):
    .venv/bin/python setup_indexes.py qa-main            # grounding cases only (fits beside 2 existing indexes)
    .venv/bin/python setup_indexes.py qa-main qa-alt     # also enables probe p08 (needs 2 free slots)
    .venv/bin/python setup_indexes.py --delete qa-alt    # remove a QA index again (qa- names only)

Safety: never deletes or modifies an index whose name does not start with "qa-", never exceeds
--slot-limit (Developer plan: 3 indexes), and skips indexes that already exist.
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from moss_qa.fixtures import guard_index_name

ROOT = Path(__file__).resolve().parent
ALLOWED = ("qa-main", "qa-alt")


def names(items):
    return {getattr(i, "name", None) or (i.get("name") if isinstance(i, dict) else str(i)) for i in items}


async def get_docs(client, name):
    try:
        docs = await client.get_docs(name)
    except TypeError:   # some SDK versions require an options argument
        docs = await client.get_docs(name, None)
    return {getattr(d, "id", None) or d["id"]: getattr(d, "text", None) or d["text"] for d in docs}


async def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("indexes", nargs="+", choices=ALLOWED)
    p.add_argument("--delete", action="store_true", help="Delete the named qa- indexes instead of creating them")
    p.add_argument("--slot-limit", type=int, default=3)
    p.add_argument("--model", default="moss-minilm")
    args = p.parse_args()

    project, key = os.environ.get("MOSS_PROJECT_ID"), os.environ.get("MOSS_PROJECT_KEY")
    if not project or not key:
        sys.exit("Set MOSS_PROJECT_ID and MOSS_PROJECT_KEY (e.g. set -a; source .env; set +a)")
    from moss import MossClient
    client = MossClient(project, key)

    existing = names(await client.list_indexes())
    print("Existing indexes:", ", ".join(sorted(existing)) or "(none)")

    if args.delete:
        for name in args.indexes:
            guard_index_name(name)
            if name in existing:
                print(f"Deleting {name}:", await client.delete_index(name))
            else:
                print(f"{name} does not exist; nothing to delete")
        return 0

    fixtures = json.loads((ROOT / "data" / "fixtures.json").read_text(encoding="utf-8"))
    todo = [n for n in args.indexes if n not in existing]
    if len(existing) + len(todo) > args.slot_limit:
        sys.exit(f"Creating {', '.join(todo)} would use {len(existing) + len(todo)} of {args.slot_limit} index slots. "
                 "Create fewer, or delete an index you no longer need in the portal first.")

    status = 0
    for name in args.indexes:
        rows = fixtures["indexes"][name]
        expected = {r["id"]: r["text"] for r in rows}
        if name in todo:
            docs = [{"id": r["id"], "text": r["text"]} for r in rows]
            print(f"Creating {name} with {len(docs)} documents (model {args.model}); this waits for the build...")
            await client.create_index(name, docs, args.model)
        else:
            print(f"{name} already exists; verifying only")
        actual = await get_docs(client, name)
        if actual == expected:
            print(f"  OK: {name} matches data/fixtures.json exactly ({len(actual)} documents)")
        else:
            status = 1
            missing = sorted(set(expected) - set(actual))
            extra = sorted(set(actual) - set(expected))
            changed = sorted(i for i in set(expected) & set(actual) if expected[i] != actual[i])
            print(f"  MISMATCH in {name}: {len(missing)} missing, {len(extra)} extra, {len(changed)} changed text")
            print("  e.g.", (missing or extra or changed)[:5])
            print("  The harness will SKIP grounding cases until getDocs returns the fixture exactly.")
    return status


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
