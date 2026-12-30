"""Generate deterministic, arbitrarily large JSON test data from Python ASTs.

Random but valid Python source is synthesized from a seed, parsed with `ast`,
and converted to plain JSON (dicts, lists, str/int/float/bool/None). The same
(width, depth, seed) always gives the same data on a given Python version
(new Python releases occasionally add AST fields).

ASTs make good store test data: deeply nested dicts and lists, with many
repeated leaves ("Name", "Load", common identifiers and constants).

The top level is a dict with one entry per function, so with a Store each
function becomes an entry (and, in sharded mode, its own shard).

Size has two dimensions:

    width: the branching factor - how much sits side by side at each level
           (functions, statements per block, items in lists/dicts/calls)
    depth: the number of levels - how far blocks and expressions nest

Size grows roughly like width ** depth, so large values of both get big
fast (-w 10 -d 6 is ~24 MB). Grow one while keeping the other small.

Usage:
    python -m fancy.gen_data -w 3 -d 3             # seed 0, to stdout
    python -m fancy.gen_data -w 1 -d 2 -p          # human-readable (indented) JSON
    python -m fancy.gen_data -w 20 -d 2            # wide and shallow
    python -m fancy.gen_data -w 2 -d 8             # narrow and deep
    python -m fancy.gen_data -w 5 -d 5 -s 42 -o big.json
    python -m fancy.gen_data --source src/fancy/store.py   # AST of an existing file instead
    python -m fancy.gen_data -w 2 -d 2 --positions # keep lineno/col_offset fields

Requires Python 3.10+.
"""

import argparse
import ast
import json
import random
import sys
from pathlib import Path
from typing import Any

from .store import format_json

WORDS = [
    "alpha", "beta", "gamma", "delta", "user", "item", "total", "count",
    "name", "value", "index", "result", "config", "data", "node", "path",
]
FUNCS = ["len", "print", "sorted", "sum", "max", "min", "str", "int"]
METHODS = ["append", "get", "items", "keys", "update", "split", "join"]
BINOPS = ["+", "-", "*", "//", "%"]
COMPARES = ["<", "<=", "==", "!=", ">", ">=", "in"]


class CodeGen:
    """Synthesizes Python source.

    width -> functions:        2 * width
             statements/block: 1 .. 1 + width // 2
             items per list/dict/call: 0 .. 1 + width // 2
    depth -> block nesting:    up to depth (1 = flat function bodies)
             expression depth: up to (depth + 1) // 2
    """

    def __init__(self, width: int = 3, depth: int = 3, seed: int = 0):
        if width < 1 or depth < 1:
            raise ValueError("width and depth must be >= 1")
        self.rng = random.Random(seed)
        self.functions = 2 * width
        self.max_stmts = 1 + width // 2
        self.max_items = 1 + width // 2
        self.max_block_depth = depth
        self.max_expr_depth = (depth + 1) // 2

    # --- expressions ---
    def name(self) -> str:
        return self.rng.choice(WORDS)

    def constant(self) -> str:
        kind = self.rng.randrange(5)
        if kind == 0:
            return repr(self.rng.choice(WORDS))
        if kind == 1:
            return repr(round(self.rng.uniform(0, 100), 2))
        if kind == 2:
            return self.rng.choice(["True", "False", "None"])
        return str(self.rng.randrange(10))  # small ints repeat often

    def expr(self, depth: int = 0) -> str:
        if depth >= self.max_expr_depth or self.rng.random() < 0.3:  # leaf
            return self.name() if self.rng.random() < 0.5 else self.constant()
        sub = lambda: self.expr(depth + 1)
        kind = self.rng.randrange(7)
        if kind == 0:
            return f"({sub()} {self.rng.choice(BINOPS)} {sub()})"
        if kind == 1:
            args = ", ".join(sub() for _ in range(self.items()))
            return f"{self.rng.choice(FUNCS)}({args})"
        if kind == 2:
            return f"{self.name()}.{self.rng.choice(METHODS)}({sub()})"
        if kind == 3:
            return "[" + ", ".join(sub() for _ in range(self.items())) + "]"
        if kind == 4:
            pairs = (f"{self.constant()}: {sub()}" for _ in range(self.items()))
            return "{" + ", ".join(pairs) + "}"
        if kind == 5:
            return f"{self.name()}[{sub()}]"
        return f"({sub()} if {self.condition(depth + 1)} else {sub()})"

    def items(self) -> int:
        return self.rng.randint(0, self.max_items)

    def condition(self, depth: int = 0) -> str:
        return f"{self.expr(depth)} {self.rng.choice(COMPARES)} {self.expr(depth)}"

    # --- statements ---
    def block(self, depth: int, indent: str) -> list[str]:
        count = self.rng.randint(1, self.max_stmts)
        return [line for _ in range(count) for line in self.stmt(depth, indent)]

    def stmt(self, depth: int, indent: str) -> list[str]:
        inner = indent + "    "
        nest = depth < self.max_block_depth
        kind = self.rng.randrange(9 if nest else 4)
        if kind == 0:
            return [f"{indent}{self.name()} = {self.expr()}"]
        if kind == 1:
            return [f"{indent}{self.name()} {self.rng.choice(BINOPS)}= {self.expr()}"]
        if kind == 2:
            return [f"{indent}{self.name()}.{self.rng.choice(METHODS)}({self.expr()})"]
        if kind == 3:
            return [f"{indent}return {self.expr()}"]
        if kind in (4, 5):
            lines = [f"{indent}if {self.condition()}:", *self.block(depth + 1, inner)]
            if self.rng.random() < 0.5:
                lines += [f"{indent}else:", *self.block(depth + 1, inner)]
            return lines
        if kind == 6:
            return [f"{indent}for {self.name()} in {self.expr()}:",
                    *self.block(depth + 1, inner)]
        if kind == 7:
            return [f"{indent}while {self.condition()}:", *self.block(depth + 1, inner)]
        return [f"{indent}try:", *self.block(depth + 1, inner),
                f"{indent}except {self.rng.choice(['ValueError', 'KeyError'])}:",
                *self.block(depth + 1, inner)]

    def function(self, index: int) -> str:
        args = ", ".join(self.rng.sample(WORDS, min(self.items(), len(WORDS))))
        name = f"{self.name()}_{index}"
        return "\n".join([f"def {name}({args}):", *self.block(1, "    ")])

    def source(self) -> str:
        return "\n\n".join(self.function(i) for i in range(self.functions)) + "\n"


def ast_to_json(node: Any, positions: bool = False) -> Any:
    """Convert an AST to plain JSON values; `_type` holds the node class."""
    if isinstance(node, ast.AST):
        out = {"_type": type(node).__name__}
        for field, value in ast.iter_fields(node):
            out[field] = ast_to_json(value, positions)
        if positions:
            for attr in node._attributes:
                out[attr] = getattr(node, attr, None)
        return out
    if isinstance(node, list):
        return [ast_to_json(n, positions) for n in node]
    if node is None or isinstance(node, (bool, int, float, str)):
        return node
    return repr(node)  # bytes, complex, Ellipsis


def module_to_data(source: str, positions: bool = False) -> dict[str, Any]:
    """One top-level entry per statement, keyed by its name where it has one."""
    tree = ast.parse(source)
    data = {}
    for i, node in enumerate(tree.body):
        key = getattr(node, "name", None) or f"{i:03}_{type(node).__name__}"
        data[key] = ast_to_json(node, positions)
    return data


def generate(
    width: int = 3, depth: int = 3, seed: int = 0, positions: bool = False
) -> dict[str, Any]:
    """Deterministic AST data for the given width, depth and seed."""
    return module_to_data(CodeGen(width, depth, seed).source(), positions)


def stats(data: Any) -> dict[str, int]:
    """Node count, leaf count, unique leaves and max depth."""
    leaves: list = []

    def walk(value: Any, depth: int) -> tuple[int, int]:
        kids = value.values() if isinstance(value, dict) else value if isinstance(value, list) else None
        if kids is None:
            leaves.append((type(value).__name__, repr(value)))
            return 1, depth
        results = [walk(k, depth + 1) for k in kids]
        return 1 + sum(n for n, _ in results), max((d for _, d in results), default=depth)

    nodes, depth = walk(data, 0)
    return {"nodes": nodes, "leaves": len(leaves), "unique_leaves": len(set(leaves)), "depth": depth}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("-w", "--width", type=int, default=3, help="breadth (default 3)")
    parser.add_argument("-d", "--depth", type=int, default=3, help="nesting (default 3)")
    parser.add_argument("-s", "--seed", type=int, default=0)
    parser.add_argument("--source", type=Path, help="use the AST of this file instead")
    parser.add_argument("--positions", action="store_true", help="keep lineno/col fields")
    parser.add_argument("--code", action="store_true", help="print the generated source")
    parser.add_argument("-o", "--output", type=Path, help="write JSON here (default stdout)")
    parser.add_argument("-p", "--pretty", action="store_true",
                        help="readable JSON: indented scopes, short containers on one line")
    parser.add_argument("--indent", type=int, default=2, help="spaces per level with --pretty")
    parser.add_argument("--line-width", type=int, default=88,
                        help="with --pretty, keep containers this short on one line (0 = never)")
    args = parser.parse_args(argv)

    if args.source:
        source = args.source.read_text()
    else:
        source = CodeGen(args.width, args.depth, args.seed).source()
    if args.code:
        print(source)
        return

    data = module_to_data(source, args.positions)
    if args.pretty:
        text = format_json(data, indent=args.indent, width=args.line_width)
    else:
        text = json.dumps(data)
    if args.output:
        args.output.write_text(text)
    else:
        print(text)
    info = stats(data)
    print(f"{len(data)} entries, {info['nodes']} nodes, {info['leaves']} leaves "
          f"({info['unique_leaves']} unique), depth {info['depth']}, {len(text)} bytes",
          file=sys.stderr)


if __name__ == "__main__":
    main()
