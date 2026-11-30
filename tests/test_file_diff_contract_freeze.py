"""Verify the additive original-file comparison freeze."""

import hashlib
import json
from pathlib import Path

import rfc8785
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]


def test_file_diff_contract_freeze():
    record = json.loads((ROOT / "docs/file-diff/contract-freeze.v1.json").read_bytes())
    assert record["status"] == "frozen"
    assert len(record["schemas"]) == 2
    for entry in record["schemas"]:
        raw = (ROOT / entry["path"]).read_bytes()
        schema = json.loads(raw)
        Draft202012Validator.check_schema(schema)
        assert hashlib.sha256(raw).hexdigest() == entry["sha256"]
        assert hashlib.sha256(rfc8785.dumps(schema)).hexdigest() == entry["jcs_sha256"]
    semantics = record["semantics"]
    raw = (ROOT / semantics["path"]).read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(raw).hexdigest() == semantics["sha256_lf"]
