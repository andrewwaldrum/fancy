"""Generate deterministic, arbitrarily large JSON test data from Python ASTs.

Random but valid Python source is synthesized from a seed, parsed with `ast`,
and converted to plain JSON (dicts, lists, str/int/float/bool/None). The same
(complexity, seed) always gives the same data on a given Python version
(new Python releases occasionally add AST fields).

ASTs make good store test data: deeply nested dicts and lists, with many
repeated leaves ("Name", "Load", common identifiers and constants).

The top level is a dict with one entry per function, so with a Store each
function becomes an entry (and, in sharded mode, its own shard).

Usage:
    python gen_data.py -c 3                  # complexity 3, seed 0, to stdout
    python gen_data.py -c 8 -s 42 -o big.json
    python gen_data.py --source store.py     # AST of an existing file instead
    python gen_data.py -c 2 --positions      # keep lineno/col_offset fields

Requires Python 3.10+.
"""

import argparse
import ast
import json
import random
import sys
from pathlib import Path
from typing import Any

WORDS = [
    "alpha", "beta", "gamma", "delta", "user", "item", "total", "count",
    "name", "value", "index", "result", "config", "data", "node", "path",
]
FUNCS = ["len", "print", "sorted", "sum", "max", "min", "str", "int"]
METHODS = ["append", "get", "items", "keys", "update", "split", "join"]
BINOPS = ["+", "-", "*", "//", "%"]
COMPARES = ["<", "<=", "==", "!=", ">", ">=", "in"]


class CodeGen:
    """Synthesizes Python source. Size grows with `complexity`:

    functions:         2 * complexity
    block nesting:     up to 1 + complexity // 2 (max 6)
    statements/block:  1 .. 2 + complexity // 2
    expression depth:  up to 1 + complexity // 3 (max 4)
    """

    def __init__(self, complexity: int, seed: int):
        if complexity < 1:
            raise ValueError("complexity must be >= 1")
        self.rng = random.Random(seed)
        self.functions = 2 * complexity
        self.max_block_depth = min(1 + complexity // 2, 6)
        self.max_stmts = 2 + complexity // 2
        self.max_expr_depth = min(1 + complexity // 3, 4)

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
        if depth >= self.max_expr_depth or self.rng.random() < 0.3:
            return self.name() if self.rng.random() < 0.5 else self.constant()
        sub = lambda: self.expr(depth + 1)
        kind = self.rng.randrange(7)
        if kind == 0:
            return f"({sub()} {self.rng.choice(BINOPS)} {sub()})"
        if kind == 1:
            args = ", ".join(sub() for _ in range(self.rng.randrange(3)))
            return f"{self.rng.choice(FUNCS)}({args})"
        if kind == 2:
            return f"{self.name()}.{self.rng.choice(METHODS)}({sub()})"
        if kind == 3:
            return "[" + ", ".join(sub() for _ in range(self.rng.randrange(4))) + "]"
        if kind == 4:
            pairs = (f"{self.constant()}: {sub()}" for _ in range(self.rng.randrange(3)))
            return "{" + ", ".join(pairs) + "}"
        if kind == 5:
            return f"{self.name()}[{sub()}]"
        return f"({sub()} if {self.condition(depth + 1)} else {sub()})"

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
        args = ", ".join(self.rng.sample(WORDS, self.rng.randrange(4)))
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


def generate(complexity: int = 3, seed: int = 0, positions: bool = False) -> dict[str, Any]:
    """Deterministic AST data for the given complexity and seed."""
    return module_to_data(CodeGen(complexity, seed).source(), positions)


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
    parser.add_argument("-c", "--complexity", type=int, default=3)
    parser.add_argument("-s", "--seed", type=int, default=0)
    parser.add_argument("--source", type=Path, help="use the AST of this file instead")
    parser.add_argument("--positions", action="store_true", help="keep lineno/col fields")
    parser.add_argument("--code", action="store_true", help="print the generated source")
    parser.add_argument("-o", "--output", type=Path, help="write JSON here (default stdout)")
    parser.add_argument("--indent", type=int, default=None)
    args = parser.parse_args(argv)

    if args.source:
        source = args.source.read_text()
    else:
        source = CodeGen(args.complexity, args.seed).source()
    if args.code:
        print(source)
        return

    data = module_to_data(source, args.positions)
    text = json.dumps(data, indent=args.indent)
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
