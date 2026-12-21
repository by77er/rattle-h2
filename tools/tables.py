#!/usr/bin/env python3
"""Makes the tables of HPACK from the text of RFC 7541, or checks that they are still those of the text.

tools/tables.py RFC7541.TXT [--check]
The text is at https://www.rfc-editor.org/rfc/rfc7541.txt.
"""

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
EOS = 256


def huffman(text):
    """The code of each symbol, as (value, length). It checks the RFC's three ways to write each one."""
    codes = {}
    pattern = r"\(\s*(\d+)\)\s+((?:\|[01]+)+)\s+([0-9a-f]+)\s+\[\s*(\d+)\]"
    for symbol, bits, value, length in re.findall(pattern, text[text.rindex("Appendix B.  Huffman Code"):]):
        bits = bits.replace("|", "")
        assert int(bits, 2) == int(value, 16) and len(bits) == int(length)
        assert int(symbol) not in codes
        codes[int(symbol)] = (int(value, 16), int(length))
    assert sorted(codes) == list(range(257))
    return [codes[symbol] for symbol in range(257)]


def static_table(text):
    """The names and values, from 1."""
    part = text[text.rindex("Appendix A.  Static Table Definition"):text.rindex("Appendix B.  Huffman Code")]
    rows = re.findall(r"^\s+\| (\d+)\s+\| (\S+)\s+\| (.*?)\s*\|$", part, re.M)
    assert [int(row[0]) for row in rows] == list(range(1, 62))
    return [(name, value) for _, name, value in rows]


def tree(codes):
    """Each node's two children: a node below 256, or 256 and a symbol. The nodes 0 to 7 are after that many 1s."""
    names = {"1" * depth: depth for depth in range(8)}
    children = {}
    for symbol, (value, length) in enumerate(codes):
        bits = format(value, f"0{length}b")
        for depth in range(length):
            node = names.setdefault(bits[:depth], len(names))
            if depth + 1 == length:
                child = 256 + symbol
            else:
                child = names.setdefault(bits[:depth + 1], len(names))
            children[node, int(bits[depth])] = child
    assert len(names) == 256 and len(children) == 512
    paths = {node: path for path, node in names.items()}
    return [children[node, bit] for node in range(256) for bit in (0, 1)], [paths[node] for node in range(256)]


def rows(items, width, indent):
    lines, line = [], ""
    for item in items:
        if line and len(line) + len(item) + 2 > width - len(indent):
            lines.append(indent + line)
            line = ""
        line += (" " if line else "") + item + ","
    lines.append(indent + line)
    return "\n".join(lines)


def files(text):
    codes, table = huffman(text), static_table(text)
    children, paths = tree(codes)
    head = "Made by tools/tables.py from the text of RFC 7541."
    yield "core/src/huffman/tables.rt", f"""//! {head}

/// The children of each node, for a 0 and for a 1. A number below 256 is a node, and otherwise it is 256 and a symbol.
/// Node `n`, if `n` is below 8, is the one after `n` 1s.
pub static TREE: [u16; 512] = [
{rows([str(child) for child in children], 100, "    ")}
];

/// The bits of each byte's code, aligned to the right, and how many there are.
pub static CODES: [u32; 256] = [
{rows([hex(value) for value, _ in codes[:256]], 100, "    ")}
];

pub static LENGTHS: [u8; 256] = [
{rows([str(length) for _, length in codes[:256]], 100, "    ")}
];
"""
    pairs = rows([f"({value}, {length})" for value, length in codes], 100, "    ").rstrip(",")
    yield "core/specs/HuffmanCode.antt", f"""-- {head}
from RattleGenerated.Prelude use ℕ
from std.List use List, [], ◌∷◌

-- Appendix B: the code of each symbol, as a number and how many bits it has. The last is EOS.
abbrev pub codes : List (ℕ × ℕ)
codes = [
{pairs}
  ]
"""
    pairs = rows([f"({int('0' + path, 2)}, {len(path)})" for path in paths], 100, "    ").rstrip(",")
    yield "core/proofs/HuffmanPaths.antt", f"""-- {head}
from RattleGenerated.Prelude use ℕ
from std.List use List, [], ◌∷◌

-- The bits on the way to each node of the tree, as a number and how many there are.
abbrev pub paths : List (ℕ × ℕ)
paths = [
{pairs}
  ]
"""
    quoted = lambda string: "b\"" + string + "\""
    yield "core/src/hpack/entries.rt", f"""//! {head}

/// Appendix A: the static table, whose first index is 1.
pub static ENTRIES: [(&[u8], &[u8]); 61] = [
{chr(10).join(f"    ({quoted(name)}, {quoted(value)})," for name, value in table)}
];
"""
    octets = lambda string: "[ " + ", ".join(str(byte) for byte in string.encode()) + " ]" if string else "[]"
    lines = [f"    -- {name}{': ' * bool(value)}{value}\n    ({octets(name)}, {octets(value)})" for name, value in table]
    body = ",\n".join(line for line in lines)
    yield "core/specs/StaticTable.antt", f"""-- {head}
from RattleGenerated.Prelude use ℕ
from std.List use List, [], ◌∷◌

-- Appendix A: the names and values of the static table, as bytes. The first has the index 1.
unfoldable pub static_table : List (List ℕ × List ℕ)
static_table = [
{body}
  ]
"""


def main():
    text = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
    for name, content in files(text):
        path = ROOT / name
        if "--check" in sys.argv:
            if path.read_text() != content:
                sys.exit(f"{name} isn't what the RFC says")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
    print("The tables are those of the RFC." if "--check" in sys.argv else "Made the tables.")


main()
