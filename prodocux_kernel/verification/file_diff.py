"""Bounded original-file comparison and source reference replay."""

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from openpyxl.utils import get_column_letter

from prodocux_kernel.intake.docx import MAX_DOCX_BYTES, profile_docx_bytes
from prodocux_kernel.intake.pdf import MAX_PDF_BYTES
from prodocux_kernel.intake.pdf_projection import extract_pdf_continuable_projection
from prodocux_kernel.intake.presentation import MAX_PRESENTATION_BYTES
from prodocux_kernel.intake.presentation_projection import (
    extract_pptx_continuable_projection,
)
from prodocux_kernel.intake.workbook import MAX_WORKBOOK_BYTES
from prodocux_kernel.intake.workbook_projection import (
    extract_xlsx_continuable_projection,
)

FILE_DIFF_INPUT_BYTES = {
    "docx": MAX_DOCX_BYTES,
    "xlsx": MAX_WORKBOOK_BYTES,
    "pdf": MAX_PDF_BYTES,
    "pptx": MAX_PRESENTATION_BYTES,
}


@dataclass
class Projection:
    units: list
    omissions: set
    parser: dict


def project(raw, fmt, *, window=None, row_key=False):
    """Project the comparison scope using Kernel format readers."""
    if window is not None and (type(window) is not int or not 1 <= window <= 50):
        raise ValueError("invalid comparison window")
    if (window is not None and fmt == "docx") or (row_key and fmt != "xlsx"):
        raise ValueError("comparison policy is unsupported for this format")
    units, omissions = [], set()

    def add(key, locator, value):
        units.append((key, locator, value))

    def coverage(result):
        omissions.update(result["coverage"]["omitted_content_classes"])
        if result["next_cursor"]:
            omissions.add("page_or_slide_window_limit")

    if fmt == "docx":
        result = profile_docx_bytes(raw, filename="source.docx")
        parser = {"name": result["schema_version"], "version": "1"}
        for p in result["paragraphs"]:
            text = p["text"]
            match = re.match(
                r"^(第[〇零一二三四五六七八九十百0-9]+條|"
                r"(?:(?:Article|Section)\s+\d+(?:\.\d+)*|\d+(?:\.\d+)+)(?=\s|[、.:：]|$))",
                text,
                re.IGNORECASE,
            )
            key = (
                ("clause", match[1].casefold()) if match else ("exact_paragraph", text)
            )
            add(key, {"paragraph": p["index"]}, text)
        for table in result["tables"]:
            if table["preview_truncated"]:
                omissions.add("table_preview_limit")
            for ri, row in enumerate(table["preview"], 1):
                for ci, cell in enumerate(row, 1):
                    loc = (table["index"], ri, ci)
                    add(
                        ("table_cell", *loc),
                        dict(zip(("table", "row", "column"), loc)),
                        cell,
                    )
        if result["preview_truncated"]:
            omissions.add("docx_preview_limit")
        if result["headers"] or result["footers"]:
            omissions.add("headers_and_footers_outside_scope")
        with ZipFile(BytesIO(raw)) as container:
            parts = set(container.namelist())
        if parts.intersection(
            {"word/comments.xml", "word/footnotes.xml", "word/endnotes.xml"}
        ):
            omissions.add("ancillary_word_content_outside_scope")
    elif fmt == "xlsx":
        cursor = None
        # Bound cumulative reparsing independently of the projection page size.
        for _ in range(8):
            result = extract_xlsx_continuable_projection(
                raw,
                contract_version="2",
                max_rows=window or 16,
                cursor=cursor,
            )
            parser = result["parser_contract"]
            omissions.update(result["coverage"]["omitted_content_classes"])
            region = result["range"]
            sheet = region["sheet_name"]
            if region["start"] == 1:
                add(("sheet", sheet), {"sheet": sheet}, region["sheet_visibility"])
            formulas = {f["cell"]: f for f in result["formula_cells"]}
            for ri, row in enumerate(result["rows"], region["start"]):
                values = {}
                for ci, value in enumerate(row, 1):
                    address = f"{get_column_letter(ci)}{ri}"
                    formula = formulas.get(address)
                    if formula is not None:
                        cached = formula["cached_value"]
                        value = {
                            "formula": formula["formula"],
                            "cached": cached,
                            "cache_state": "missing" if cached is None else "present",
                        }
                    if value is not None:
                        column = get_column_letter(ci)
                        if row_key:
                            values[column] = value
                        else:
                            add(
                                ("cell", sheet, address),
                                {"sheet": sheet, "cell": address},
                                value,
                            )
                if row_key and values:
                    identity = row[0]
                    if identity is None:
                        omissions.add("row_key_missing")
                    else:
                        add(
                            ("row", sheet, type(identity).__name__, identity),
                            {"sheet": sheet, "row": ri, "key_cell": f"A{ri}"},
                            values,
                        )
            cursor = result["next_cursor"]
            if not cursor:
                break
        if cursor:
            omissions.add("worksheet_range_budget")
    elif fmt == "pdf":
        result = extract_pdf_continuable_projection(raw, max_pages=window or 12)
        parser = result["parser_contract"]
        coverage(result)
        for page in result["pages"]:
            if not page["ocr_required"]:
                text = page["text"].strip()
                add(("page", text.splitlines()[0]), {"page": page["page_number"]}, text)
    elif fmt == "pptx":
        result = extract_pptx_continuable_projection(raw, max_slides=window or 12)
        parser = result["parser_contract"]
        coverage(result)
        for slide in result["slides"]:
            shapes = [
                {"shape": sh["shape_id"], "text": sh["text"], "table": sh["table"]}
                for sh in slide["shapes"]
                if sh["text"] or sh["table"]
            ]
            if any(sh["is_picture"] for sh in slide["shapes"]):
                omissions.add("picture_content_outside_scope")
            if slide["speaker_notes"]:
                omissions.add("speaker_notes_outside_scope")
            if shapes and shapes[0]["text"]:
                title = shapes[0]["text"].splitlines()[0]
                add(("slide", title), {"slide": slide["slide_number"]}, shapes)
            else:
                omissions.add("slide_without_text_anchor")
    else:
        raise ValueError("unsupported format")
    return Projection(units, omissions, parser)


def digest(raw):
    return sha256(raw).hexdigest()


def stable_bytes(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def reference(source, projection, unit):
    _, locator, value = unit
    return {
        "source_sha256": source,
        "parser": projection.parser,
        "locator": locator,
        "value_sha256": digest(stable_bytes(value)),
        "value": value,
    }


def _align_pdf_pages(before, after):
    """Use shared body lines only for pages without a first-line match."""
    def candidates(groups, other):
        return {
            key: set(unit[2].splitlines()[1:]) - {""}
            for key, (unit,) in (
                (key, units)
                for key, units in groups.items()
                if key not in other and len(units) == 1
            )
        }

    left, right = candidates(before, after), candidates(after, before)
    edges = defaultdict(set)
    for a, lines in left.items():
        for b, other in right.items():
            shared = len(lines & other)
            if shared >= 2 and shared * 2 > max(len(lines), len(other)):
                edges[(0, a)].add((1, b))
                edges[(1, b)].add((0, a))

    # Keep every candidate in a connected component so ties stay ambiguous.
    visited = set()
    for start in edges:
        if start in visited:
            continue
        pending = [start]
        component = [[], []]
        while pending:
            node = pending.pop()
            if node in visited:
                continue
            visited.add(node)
            side, key = node
            component[side].append(key)
            pending.extend(edges[node] - visited)
        anchor = ("page_body", start[1][1])
        for groups, keys in zip((before, after), component):
            units = [groups.pop(key)[0] for key in keys]
            groups[anchor] = sorted(units, key=lambda unit: unit[1]["page"])


def compare(before, after, fmt, *, max_events=2000, **policy):
    """Compare same-format bytes without treating omitted units as absent."""
    if type(max_events) is not int or not 1 <= max_events <= 2000:
        raise ValueError("invalid comparison event limit")
    left, right = (project(raw, fmt, **policy) for raw in (before, after))
    before_sha, after_sha = digest(before), digest(after)
    groups = []
    for proj in (left, right):
        grouped = defaultdict(list)
        for unit in proj.units:
            grouped[unit[0]].append(unit)
        groups.append(grouped)

    # Use type-sensitive encoded identity and comparison for spreadsheet values.
    changes, ambiguous = [], []
    common_order = [[], []]
    a_groups, b_groups = groups
    if fmt == "pdf":
        _align_pdf_pages(a_groups, b_groups)
    for key in dict.fromkeys((*a_groups, *b_groups)):
        a, b = a_groups.get(key, []), b_groups.get(key, [])
        aa = [reference(before_sha, left, unit) for unit in a]
        bb = [reference(after_sha, right, unit) for unit in b]
        if len(a) > 1 or len(b) > 1:
            ambiguous.append({"key": key, "before": aa, "after": bb})
        elif a and b:
            if fmt == "pptx":
                common_order[0].append((a[0][1]["slide"], key))
                common_order[1].append((b[0][1]["slide"], key))
            if _comparison_value(fmt, a[0][2]) != _comparison_value(fmt, b[0][2]):
                changes.append({"kind": "changed", "before": aa[0], "after": bb[0]})
        elif (a and not right.omissions) or (b and not left.omissions):
            changes.append(
                {
                    "kind": "removed" if a else "added",
                    "before": aa[0] if a else None,
                    "after": bb[0] if b else None,
                }
            )
    orders = [[key for _, key in sorted(items)] for items in common_order]
    if orders[0] != orders[1]:
        new_positions = {key: index for index, key in enumerate(orders[1])}
        for index, old_key in enumerate(orders[0]):
            if index != new_positions[old_key]:
                changes.append(
                    {
                        "kind": "order_changed",
                        "before": reference(before_sha, left, a_groups[old_key][0]),
                        "after": reference(after_sha, right, b_groups[old_key][0]),
                    }
                )

    truncated = len(changes) + len(ambiguous) > max_events
    if truncated:
        ambiguous = ambiguous[:max_events]
        changes = changes[: max_events - len(ambiguous)]
    return {
        "schema_version": "prodocux_file_diff_result_v1",
        "truncated": truncated,
        "format": fmt,
        "scope": "projected_content",
        "policy": {
            "window": policy.get("window"),
            "row_key": policy.get("row_key", False),
        },
        "coverage": {
            "before": sorted(left.omissions),
            "after": sorted(right.omissions),
        },
        "status": "partial"
        if left.omissions or right.omissions or ambiguous or truncated
        else "complete_in_scope",
        "source_sha256": {"before": before_sha, "after": after_sha},
        "changes": changes,
        "ambiguities": ambiguous,
    }


def _comparison_value(fmt, value):
    if fmt == "pptx":
        # Shape IDs are source locators. Re-export may assign new IDs.
        value = [{"text": item["text"], "table": item["table"]} for item in value]
    return stable_bytes(value)


def replay(raw, fmt, ref, **policy):
    """Recompute a reference from the exact original and projection policy."""
    if digest(raw) != ref["source_sha256"]:
        raise ValueError("source changed")
    projection = project(raw, fmt, **policy)
    matches = [unit for unit in projection.units if unit[1] == ref["locator"]]
    if (
        len(matches) != 1
        or reference(ref["source_sha256"], projection, matches[0]) != ref
    ):
        raise ValueError("reference mismatch")
    return matches[0][2]
