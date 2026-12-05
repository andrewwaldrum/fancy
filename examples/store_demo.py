"""Demos for store.py.

python examples/store_demo.py                         # basic walkthrough
python examples/store_demo.py -w 2 -d 2               # generated AST data (see fancy.gen_data)
python examples/store_demo.py -w 2 -d 2 -m sharded    # ... in sharded mode
python examples/store_demo.py --json data.json        # any JSON file
python examples/store_demo.py -w 1 -d 2 --as-json     # readable JSON instead of the tree
"""

import argparse
from dataclasses import dataclass

from fancy.gen_data import generate
from fancy.store import (
    dissoc,
    gc,
    json_to_dict,
    show,
    store_to_json,
    to_store,
    with_mode,
)


def basic_demo():
    @dataclass
    class User:
        name: str
        tags: list

    store = to_store(
        {
            "title": "Hello",
            "count": 3,
            "config": {"debug": True, "retries": 3},
            "alice": User("Alice", ["admin", "dev"]),
            "bob": User("Bob", ["dev"]),
        }
    )

    assert store["config"] == {"debug": True, "retries": 3}
    assert store["alice"] == User("Alice", ["admin", "dev"])

    # "dev" and 3 are stored once, no matter how often they appear
    assert list(store.content.values()).count("dev") == 1
    assert list(store.content.values()).count(3) == 1

    # immutable updates, and gc removes orphaned content
    smaller = dissoc(store, "alice")
    assert "alice" not in smaller and "alice" in store
    assert "admin" in smaller.content.values()
    assert "admin" not in gc(smaller).content.values()

    print(f"{len(store)} entries, {len(store.content)} unique leaf values")
    print("structure of 'bob':", store.children["bob"])
    print("============================")
    print("content", store.content)
    print("============================")

    print("all good")

    print(store_to_json(store, indent=2))
    print()
    print(show(store))
    print()
    print(show(with_mode(store, "sharded")))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="store.py demos")
    parser.add_argument("--json", help="load this JSON file into a store")
    parser.add_argument("-w", "--width", type=int, help="generated data width")
    parser.add_argument("-d", "--depth", type=int, help="generated data depth")
    parser.add_argument("-s", "--seed", type=int, default=0)
    parser.add_argument(
        "-m", "--mode", choices=["unified", "sharded"], default="unified"
    )
    parser.add_argument("--no-refs", action="store_true", help="hide reference tables")
    parser.add_argument(
        "--as-json",
        action="store_true",
        help="print the store's values as readable JSON",
    )
    parser.add_argument("--line-width", type=int, default=88, help="for --as-json")
    args = parser.parse_args(argv)

    if args.json:
        data = json_to_dict(args.json)
    elif args.width or args.depth:
        data = generate(width=args.width or 1, depth=args.depth or 1, seed=args.seed)
    else:
        basic_demo()
        return
    store = to_store(data, mode=args.mode)
    if args.as_json:
        print(store_to_json(store, indent=2, width=args.line_width))
    else:
        print(show(store, references=not args.no_refs))


if __name__ == "__main__":
    main()
