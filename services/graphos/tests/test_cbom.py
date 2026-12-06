"""The cryptography inventory (``cbom.cdx.json``, ADR-0018) lists what the source calls.

The test reads every module with :mod:`ast` and compares the cryptographic calls
it finds, as ``(file, symbol)`` pairs, with the occurrences the CBOM lists. A new
call, or one that went away, fails it until the inventory says so too.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

SERVICE = Path(__file__).resolve().parents[1]
CBOM = SERVICE / "cbom.cdx.json"
SOURCE = SERVICE / "src" / "graphos"

# Modules whose every call counts.
_STDLIB = ("hashlib", "hmac", "secrets", "random", "ssl")
# Libraries nothing imports today: the first import of one has to be listed.
_OTHER = ("Crypto", "argon2", "bcrypt", "nacl", "passlib", "OpenSSL")
# PyJWT names that sign, verify or load a key (reading a header does neither).
_JWT = ("encode", "decode", "PyJWK", "PyJWKClient", "PyJWKSet")
_ALGORITHM = re.compile(r"(ES|RS|PS|HS)(256|384|512)|EdDSA|S256")
_SQL = re.compile(r"\b(md5|sha1|sha224|sha256|sha384|sha512|digest|crypt|gen_salt|pgp_\w+)\(")


def _symbols(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                # An alias would hide the calls from the attribute check below.
                if top in _OTHER or (top in (*_STDLIB, "jwt") and alias.asname):
                    found.add(f"import:{alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            if top == "cryptography" and not node.module.endswith("exceptions"):
                found.update(f"cryptography:{a.name}" for a in node.names)
            elif top in (*_STDLIB, "jwt", *_OTHER):
                found.update(f"{top}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            module, name = node.value.id, node.attr
            if (module in _STDLIB or (module == "jwt" and name in _JWT)
                    or (module == "os" and name == "urandom")):
                found.add(f"{module}.{name}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _ALGORITHM.fullmatch(node.value):
                found.add(f"alg:{node.value}")
            found.update(f"sql:{m}" for m in _SQL.findall(node.value))
    return found


def _used() -> set[tuple[str, str]]:
    return {
        (path.relative_to(SERVICE).as_posix(), symbol)
        for path in SOURCE.rglob("*.py")
        for symbol in _symbols(ast.parse(path.read_text(encoding="utf-8")))
    }


def _assets() -> list[dict]:
    return json.loads(CBOM.read_text(encoding="utf-8"))["components"]


def test_the_cbom_lists_every_cryptographic_call_and_no_other():
    listed = {
        (o["location"], o["symbol"])
        for asset in _assets() for o in asset["evidence"]["occurrences"]
    }
    used = _used()
    assert not used - listed, f"in the source, not in cbom.cdx.json: {sorted(used - listed)}"
    assert not listed - used, f"in cbom.cdx.json, not in the source: {sorted(listed - used)}"


def test_every_cbom_entry_says_what_it_is_and_what_it_is_for():
    assets = _assets()
    refs = [a["bom-ref"] for a in assets]
    assert len(refs) == len(set(refs))
    for asset in assets:
        assert asset["type"] == "cryptographic-asset", asset["name"]
        assert asset["cryptoProperties"]["algorithmProperties"]["primitive"], asset["name"]
        purposes = [p["value"] for p in asset["properties"] if p["name"] == "graphos:purpose"]
        assert purposes and purposes[0].strip(), asset["name"]
        assert asset["evidence"]["occurrences"], asset["name"]


def test_the_scan_sees_the_ways_a_call_can_be_written():
    code = (
        "import hashlib as h\n"
        "from hashlib import blake2b\n"
        "import bcrypt\n"
        "from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305\n"
        "x = secrets.token_hex(8); y = jwt.encode({}, k, algorithm='HS256')\n"
        "q = 'SELECT sha256(body) FROM t'\n"
    )
    assert _symbols(ast.parse(code)) == {
        "import:hashlib", "hashlib.blake2b", "import:bcrypt", "cryptography:ChaCha20Poly1305",
        "secrets.token_hex", "jwt.encode", "alg:HS256", "sql:sha256",
    }
