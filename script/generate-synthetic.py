#!/usr/bin/env python3
"""Generate the synthetic CGM binary-encoding corpus, byte-exactly, and
emit the expectations manifest alongside it.

The framing mirrors `Cgm::Binary::Parser` in the eikogram/eikogram-cgm-ruby gem — the
ISO/IEC 8632-3 rules the gem's specs pin octet by octet. The 16-bit
header word carries the element class in bits 15 to 12, the identifier
in bits 11 to 5, and the short-form parameter length in bits 4 to 0. A
short-form length of 31 announces the long form: one or more partition
words follow, each with a continuation bit in bit 15 and a partition
length in bits 14 to 0, each partition followed by one pad octet when
its length is odd.

Run from the repository root:  python3 script/generate-synthetic.py
"""
import hashlib
import json
import pathlib
import struct

ROOT = pathlib.Path(__file__).resolve().parent.parent
SYNTHETIC = ROOT / "corpus" / "synthetic"

LONG_FORM = 31
CONTINUATION = 0x8000
PARTITION_LENGTH = 0x7FFF


def header_word(class_bits: int, ident: int, length: int) -> bytes:
    word = (class_bits << 12) | ((ident & 0x7F) << 5) | (length & 0x1F)
    return struct.pack(">H", word)


def short_element(class_bits: int, ident: int, params: bytes = b"") -> bytes:
    assert len(params) <= 30, "short form holds at most 30 octets"
    out = header_word(class_bits, ident, len(params)) + params
    if len(params) % 2 == 1:
        out += b"\x00"
    return out


def long_element(class_bits: int, ident: int, partitions: list[bytes]) -> bytes:
    out = header_word(class_bits, ident, LONG_FORM)
    for index, data in enumerate(partitions):
        word = CONTINUATION | len(data) if index + 1 < len(partitions) else len(data)
        out += struct.pack(">H", word & PARTITION_LENGTH | (CONTINUATION if index + 1 < len(partitions) else 0))
        out += data
        if len(data) % 2 == 1:
            out += b"\x00"
    return out


def delimiter(ident: int, params: bytes = b"") -> bytes:
    return short_element(0, ident, params)


def metafile_descriptor(ident: int, params: bytes = b"") -> bytes:
    return short_element(1, ident, params)


def picture_descriptor(ident: int, params: bytes = b"") -> bytes:
    return short_element(2, ident, params)


def control(ident: int, params: bytes = b"") -> bytes:
    return short_element(3, ident, params)


FIXTURES = {}

# A full well-formed picture: delimiters, descriptors, control, payload.
# The parameters are valid for their catalogue kinds: the string kind is
# length-prefixed with one octet, and an extent is two VDC points, four
# signed integers at the default two-octet precision.
FIXTURES["minimal-picture.cgm"] = (
    delimiter(1, b"\x01B")                  # BEGIN METAFILE, string "B"
    + metafile_descriptor(1, b"\x00\x01")   # METAFILE VERSION, integer 1
    + delimiter(4)                          # BEGIN PICTURE BODY
    + control(5, b"\x00\x00\x00\x00\x00d\x01\x2c")  # CLIP RECTANGLE (0,0)-(100,300)
    + delimiter(5)                          # END PICTURE
    + delimiter(2)                          # END METAFILE
)

# Every odd-length parameter list carries one pad octet: the auxiliary
# colour holds one octet at the default colour precision.
FIXTURES["odd-length-params.cgm"] = (
    delimiter(1, b"\x01c")
    + metafile_descriptor(1, b"\x00\x01")
    + control(3, b"\xAA")           # AUXILIARY COLOUR, one odd octet
    + control(4, b"\x00\x01")       # TRANSPARENCY, enum :on
    + delimiter(2)                  # END METAFILE
)

# Long-form headers with partitioned parameter lists over the raw
# METAFILE ELEMENT LIST kind.
FIXTURES["long-form-headers.cgm"] = (
    delimiter(1, b"\x01l")
    + metafile_descriptor(1, b"\x00\x01")
    + long_element(1, 15, [bytes(range(20)), bytes(range(10))])
    + long_element(1, 15, [bytes(31)])
    + delimiter(2)                  # END METAFILE
)

# Precision descriptors at the class-1 identifiers the catalogue names.
# The real precision carries the (form, exponent width, mantissa width)
# triple; the scaling mode carries the mode enum and a fixed-point factor.
FIXTURES["precision-switches.cgm"] = (
    delimiter(1, b"\x01P")
    + metafile_descriptor(4, b"\x00\x10")          # INTEGER PRECISION, 16 bits
    + metafile_descriptor(5, b"\x00\x01\x00\x08\x00\x17")  # REAL PRECISION, floating 8/23
    + metafile_descriptor(6, b"\x00\x10")          # INDEX PRECISION, 16 bits
    + picture_descriptor(1, b"\x00\x00\x00\x01\x00\x00")  # SCALING MODE, abstract 1.0
    + delimiter(2)
)

INVALID = {
    "truncated-header.cgm",
    "truncated-parameters.cgm",
    "truncated-partition.cgm",
}

# (invalid) The stream ends in the middle of an element header.
FIXTURES["truncated-header.cgm"] = b"\x10"

# (invalid) The short-form parameter list runs past the end of the stream.
FIXTURES["truncated-parameters.cgm"] = (
    struct.pack(">H", (1 << 12) | (1 << 5) | 8) + b"\x00\x01"
)

# (invalid) A long-form element whose partition data is incomplete.
FIXTURES["truncated-partition.cgm"] = (
    struct.pack(">H", (3 << 12) | (5 << 5) | LONG_FORM)
    + struct.pack(">H", 6)
    + b"\x00\x01"
)


def count_elements(content: bytes) -> int:
    """Walk the framing, counting elements (the generator's own oracle)."""
    count = 0
    cursor = 0
    while cursor < len(content):
        (first, second) = content[cursor], content[cursor + 1]
        word = (first << 8) | second
        length = word & 0x1F
        if length == LONG_FORM:
            cursor += 2
            while True:
                (p_first, p_second) = content[cursor], content[cursor + 1]
                p_word = (p_first << 8) | p_second
                p_len = p_word & PARTITION_LENGTH
                cursor += 2 + p_len + (p_len % 2)
                if not p_word & CONTINUATION:
                    break
        else:
            cursor += 2 + length + (length % 2)
        count += 1
    return count


def main() -> None:
    SYNTHETIC.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": 1,
        "suite": "cgm-testsuite",
        "oracle": {
            "engine": "eikogram/eikogram-cgm-ruby (Cgm::Binary::Parser)",
            "framing": "ISO/IEC 8632-3 element framing",
        },
        "fixtures": {},
    }
    for name, content in sorted(FIXTURES.items()):
        (SYNTHETIC / name).write_bytes(content)
        valid = name not in INVALID
        entry = {
            "sha256": hashlib.sha256(content).hexdigest(),
            "size": len(content),
            "status": "ok" if valid else "error",
        }
        if valid:
            entry["elements"] = count_elements(content)
        else:
            entry["error"] = "typed parse error"
        manifest["fixtures"][f"synthetic/{name}"] = entry
    pathlib.Path("expectations/manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"wrote {len(FIXTURES)} synthetic fixtures and the manifest")


if __name__ == "__main__":
    main()
