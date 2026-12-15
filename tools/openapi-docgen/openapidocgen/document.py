"""Rendering endpoint docs as markdown, and merging them into existing files.

A controller file looks like this (see ``Templates/API endpoint.md`` in the
documentation vault)::

    ---
    <properties>
    ---

    ## <endpoint name>

    ### %% fold %% #GET /groups/{groupId}

    **Beschrijving:**
    ...

Every endpoint is a list of *blocks*, each introduced by a bold label line
(``**Toegang:**``). Regenerating a file keeps whatever the spec cannot know:
the properties, hand-written titles, descriptions, access rules, table
explanations, examples, extra blocks and endpoints that are documented but not
implemented yet.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .model import Endpoint, StatusCode, endpoint_key, sort_key

TEMPLATE_VERSION = "v1"

# Canonical labels, in render order.
DESCRIPTION = "Beschrijving"
ACCESS = "Toegang"
PATH_PARAMS = "Path parameters"
QUERY_PARAMS = "Query parameters"
EXAMPLE_REQUEST = "Voorbeeld request"
REQUEST_BODY = "Request body"
EXAMPLE_BODY = "Voorbeeld request body"
EXAMPLE_RESPONSE = "Voorbeeld response"
STATUS_CODES = "Response status codes"
LABELS = [
    DESCRIPTION, ACCESS, PATH_PARAMS, QUERY_PARAMS, EXAMPLE_REQUEST,
    REQUEST_BODY, EXAMPLE_BODY, EXAMPLE_RESPONSE, STATUS_CODES,
]
TABLE_LABELS = {PATH_PARAMS, QUERY_PARAMS, REQUEST_BODY, STATUS_CODES}

HEADERS = {
    PATH_PARAMS: ["Parameter naam", "Parameter type", "Toelichting"],
    QUERY_PARAMS: ["Parameter naam", "Parameter type", "Verplicht", "Toelichting"],
    REQUEST_BODY: ["Request veld", "Veld type", "Verplicht", "Validatie"],
    STATUS_CODES: ["Http code", "Error code", "Toelichting"],
}

ENDPOINT_HEADING_RE = re.compile(
    r"^###\s+(?:%%\s*fold\s*%%\s*)?#([A-Za-z]+)\s+(\S+)\s*$"
)
LABEL_RE = re.compile(r"^\*\*\s*([^*]+?)\s*:?\s*\*\*\s*:?\s*(.*)$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")
SEPARATOR_CELL_RE = re.compile(r"^:?-+:?$")


# ======================================================================= model


@dataclass
class Block:
    label: str  # canonical label, or the label as written for unknown blocks
    lines: list[str]  # content below the label, without surrounding blank lines


@dataclass
class Section:
    """A level-2 section of a doc file (normally one endpoint)."""

    title: str
    method: str | None = None
    path: str | None = None
    heading: str = ""  # the raw ``###`` line
    intro: list[str] = field(default_factory=list)  # lines between ## and ###
    lead: list[str] = field(default_factory=list)  # lines between ### and first label
    blocks: list[Block] = field(default_factory=list)
    raw: list[str] = field(default_factory=list)  # every line, including ``##``

    @property
    def key(self) -> str | None:
        if self.method and self.path:
            return endpoint_key(self.method, self.path)
        return None

    def block(self, label: str) -> Block | None:
        return next((b for b in self.blocks if b.label == label), None)


@dataclass
class ParsedDoc:
    frontmatter: list[str] | None  # lines between the ``---`` markers
    preamble: list[str]
    sections: list[Section]


# ===================================================================== parsing


def canonical_label(text: str) -> str:
    lowered = text.strip().rstrip(":").strip().lower()
    for label in LABELS:
        if label.lower() == lowered:
            return label
    aliases = {
        "voorbeeld request body": EXAMPLE_BODY,
        "request body voorbeeld": EXAMPLE_BODY,
        "voorbeeld response body": EXAMPLE_RESPONSE,
        "toegang/permissies": ACCESS,
        "permissies": ACCESS,
        "status codes": STATUS_CODES,
    }
    return aliases.get(lowered, text.strip().rstrip(":").strip())


def parse_document(text: str) -> ParsedDoc:
    lines = text.replace("\r\n", "\n").split("\n")
    frontmatter: list[str] | None = None
    index = 0
    if lines and lines[0].strip() == "---":
        for end in range(1, len(lines)):
            if lines[end].strip() == "---":
                frontmatter = lines[1:end]
                index = end + 1
                break

    preamble: list[str] = []
    sections: list[Section] = []
    current: Section | None = None
    in_fence = False
    for line in lines[index:]:
        if FENCE_RE.match(line):
            in_fence = not in_fence
        if not in_fence and line.startswith("## "):
            current = Section(title=line[3:].strip(), raw=[line])
            sections.append(current)
            continue
        if current is None:
            preamble.append(line)
        else:
            current.raw.append(line)

    for section in sections:
        _parse_section(section)
    return ParsedDoc(frontmatter, _trim(preamble), sections)


def _parse_section(section: Section) -> None:
    body = section.raw[1:]
    in_fence = False
    block: Block | None = None
    seen_heading = False
    for line in body:
        fence = FENCE_RE.match(line)
        if not in_fence and not seen_heading:
            match = ENDPOINT_HEADING_RE.match(line.strip())
            if match:
                section.method = match.group(1).upper()
                section.path = match.group(2)
                section.heading = line.strip()
                seen_heading = True
                continue
            section.intro.append(line)
            if fence:
                in_fence = not in_fence
            continue
        if not in_fence:
            label = LABEL_RE.match(line.strip())
            name = canonical_label(label.group(1)) if label else ""
            inline = label.group(2).strip() if label else ""
            # "**Note** some text" is prose; only known labels may carry inline text.
            if label and (not inline or name in LABELS):
                block = Block(name, [inline] if inline else [])
                section.blocks.append(block)
                continue
        if fence:
            in_fence = not in_fence
        (block.lines if block else section.lead).append(line)
    section.intro = _trim(section.intro)
    section.lead = _trim(section.lead)
    for b in section.blocks:
        b.lines = _trim(b.lines)


def _trim(lines: list[str]) -> list[str]:
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def parse_table(lines: list[str]) -> tuple[list[list[str]], list[str], list[str]]:
    """Split a table block into (rows, lines before the table, lines after it).

    The header row and the separator row are dropped from *rows*.
    """
    before: list[str] = []
    rows: list[list[str]] = []
    after: list[str] = []
    state = "before"
    for line in lines:
        is_row = line.strip().startswith("|")
        if state == "before" and is_row:
            state = "table"
        elif state == "table" and not is_row:
            state = "after"
        if state == "before":
            before.append(line)
        elif state == "table":
            rows.append(split_row(line))
        else:
            after.append(line)
    rows = rows[1:]  # header
    if rows and all(SEPARATOR_CELL_RE.match(cell) for cell in rows[0]):
        rows = rows[1:]
    return rows, _trim(before), _trim(after)


def split_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith("\\|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in CELL_SPLIT_RE.split(stripped)]


# =================================================================== rendering


def escape_cell(text: str) -> str:
    text = " ".join(str(text).split())
    return CELL_SPLIT_RE.sub(r"\\|", text)


def format_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    width = len(headers)
    rows = [(r + [""] * width)[:width] for r in rows]
    widths = [max([len(headers[i]), 3, *(len(r[i]) for r in rows)]) for i in range(width)]

    def line(cells: list[str]) -> str:
        return "| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(cells)) + " |"

    return [line(headers), "| " + " | ".join("-" * w for w in widths) + " |", *map(line, rows)]


def yes_no(value: bool) -> str:
    return "Ja" if value else "Nee"


def code_block(content: str, lang: str = "") -> list[str]:
    return [f"```{lang}", *content.split("\n"), "```"]


def generated_blocks(endpoint: Endpoint) -> list[Block]:
    """The blocks the spec produces for *endpoint*, in template order."""
    blocks: list[Block] = []
    description = endpoint.description.split("\n") if endpoint.description else []
    if endpoint.deprecated:
        description = ["> [!warning] Deprecated", "> Deze endpoint wordt uitgefaseerd.",
                       *([""] if description else []), *description]
    blocks.append(Block(DESCRIPTION, description))
    blocks.append(Block(ACCESS, [f"- {rule}" for rule in endpoint.access]))
    if endpoint.path_params:
        blocks.append(Block(PATH_PARAMS, format_table(HEADERS[PATH_PARAMS], [
            [p.name, p.type, escape_cell(p.description)] for p in endpoint.path_params
        ])))
    if endpoint.query_params:
        blocks.append(Block(QUERY_PARAMS, format_table(HEADERS[QUERY_PARAMS], [
            [p.name, p.type, yes_no(p.required), escape_cell(p.description)]
            for p in endpoint.query_params
        ])))
    blocks.append(Block(EXAMPLE_REQUEST, code_block(endpoint.example_request)))
    if endpoint.has_body:
        blocks.append(Block(REQUEST_BODY, format_table(HEADERS[REQUEST_BODY], [
            [escape_cell(f.name), escape_cell(f.type), yes_no(f.required), escape_cell(f.validation)]
            for f in endpoint.body_fields
        ])))
        if endpoint.example_body is not None:
            blocks.append(Block(EXAMPLE_BODY, code_block(endpoint.example_body, "json")))
    if endpoint.example_response is not None:
        blocks.append(Block(EXAMPLE_RESPONSE, code_block(endpoint.example_response, "json")))
    else:
        blocks.append(Block(EXAMPLE_RESPONSE, ["Geen response body."]))
    blocks.append(Block(STATUS_CODES, status_table(endpoint.status_codes)))
    return blocks


def status_table(rows: list[StatusCode]) -> list[str]:
    return format_table(HEADERS[STATUS_CODES], [
        [r.code, r.error_code or "", escape_cell(r.description)] for r in rows
    ])


def render_section(section: Section) -> list[str]:
    out = [f"## {section.title}", ""]
    if section.intro:
        out += [*section.intro, ""]
    out += [section.heading, ""]
    if section.lead:
        out += [*section.lead, ""]
    for block in section.blocks:
        out.append(f"**{block.label}:**")
        if block.label in TABLE_LABELS and block.lines and block.lines[0].startswith("|"):
            out.append("")  # tables need a blank line above them
        out += block.lines
        out.append("")
    return out


def heading_for(endpoint: Endpoint) -> str:
    return f"### %% fold %% #{endpoint.method} {endpoint.path}"


# ===================================================================== merging


@dataclass
class MergeResult:
    text: str
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)  # in the doc, not in the spec
    removed: list[str] = field(default_factory=list)  # pruned


def build_frontmatter(date: str, author: str = "") -> list[str]:
    return [
        f"Template versie: {TEMPLATE_VERSION}",
        f"Datum introductie: {date}",
        f"Laatste update: {date}",
        f"Auteur(s): {author}".rstrip(),
        "Reviewer(s):",
        "pull request log:",
    ]


def merge_document(
    endpoints: list[Endpoint],
    existing_text: str | None,
    *,
    date: str,
    author: str = "",
    prune: bool = False,
    sort: bool = False,
) -> MergeResult:
    """Merge generated *endpoints* into *existing_text* (``None`` for a new file).

    Existing endpoints keep their order unless *sort* is set; new endpoints are
    slotted in at their CRUD position (see :func:`sort_key`).
    """
    existing = parse_document(existing_text) if existing_text is not None else None
    old_sections = existing.sections if existing else []
    old_by_key = {s.key: s for s in old_sections if s.key}

    result = MergeResult(text="")
    merged_by_key: dict[str, Section] = {}
    added: list[Section] = []
    for endpoint in endpoints:
        old = old_by_key.get(endpoint.key)
        section = merge_endpoint(endpoint, old)
        merged_by_key[endpoint.key] = section
        label = f"{endpoint.method} {endpoint.path}"
        if old is None:
            result.added.append(label)
            added.append(section)
        elif render_section(old) != render_section(section):
            result.updated.append(label)
    spec_keys = set(merged_by_key)

    ordered: list[Section] = []
    placed: set[str] = set()
    for old in old_sections:
        if not old.key or old.key in placed:
            continue
        placed.add(old.key)
        if old.key in spec_keys:
            ordered.append(merged_by_key[old.key])
            continue
        label = f"{old.method} {old.path}"
        if prune:
            result.removed.append(label)
        else:
            result.kept.append(label)
            ordered.append(old)

    def key_of(section: Section) -> tuple:
        return sort_key(section.method or "", section.path or "")

    if sort:
        ordered = sorted(ordered + added, key=key_of)
    else:
        for section in sorted(added, key=key_of):
            index = next(
                (i for i, other in enumerate(ordered) if key_of(other) > key_of(section)),
                len(ordered),
            )
            ordered.insert(index, section)

    # Hand-written sections without an endpoint heading stay right after the
    # endpoint (or preamble) they followed.
    anchored: dict[str | None, list[Section]] = {}
    anchor: str | None = None
    for old in old_sections:
        if old.key:
            anchor = old.key
        else:
            anchored.setdefault(anchor, []).append(old)

    body: list[str] = []
    preamble = existing.preamble if existing else []
    if preamble:
        body += [*preamble, ""]
    for section in anchored.get(None, []):
        body += raw_section(section)
    emitted = set()
    for section in ordered:
        body += render_section(section) if section.key in spec_keys else raw_section(section)
        emitted.add(section.key)
        for extra in anchored.get(section.key, []):
            body += raw_section(extra)
    for key, extras in anchored.items():
        if key is not None and key not in emitted:  # anchor was pruned
            for extra in extras:
                body += raw_section(extra)
    body_text = "\n".join(_trim(body)) + "\n"

    if existing and existing.frontmatter is not None:
        frontmatter = list(existing.frontmatter)
        old_body = raw_body(existing_text)
        if old_body != body_text:
            frontmatter = [
                f"Laatste update: {date}" if line.startswith("Laatste update:") else line
                for line in frontmatter
            ]
    elif existing:
        frontmatter = None  # the file had no properties; do not invent them
    else:
        frontmatter = build_frontmatter(date, author)

    head = ["---", *frontmatter, "---", "", ""] if frontmatter is not None else []
    result.text = "\n".join(head) + body_text
    return result


def raw_body(text: str) -> str:
    """The text after the properties block, normalised like a rendered body."""
    lines = text.replace("\r\n", "\n").split("\n")
    if lines and lines[0].strip() == "---":
        for end in range(1, len(lines)):
            if lines[end].strip() == "---":
                lines = lines[end + 1:]
                break
    return "\n".join(_trim(lines)) + "\n"


def raw_section(section: Section) -> list[str]:
    return [*_trim(section.raw), ""]


def merge_endpoint(endpoint: Endpoint, old: Section | None) -> Section:
    generated = generated_blocks(endpoint)
    section = Section(
        title=endpoint.title,
        method=endpoint.method,
        path=endpoint.path,
        heading=heading_for(endpoint),
        blocks=generated,
    )
    if old is None:
        return section

    if not endpoint.explicit_title and old.title:
        section.title = old.title
    section.intro = old.intro
    section.lead = old.lead

    blocks: list[Block] = []
    for block in generated:
        previous = old.block(block.label)
        blocks.append(merge_block(endpoint, block, previous))
    if endpoint.example_body is None and endpoint.has_body:
        previous = old.block(EXAMPLE_BODY)
        if previous is not None:
            index = next(i for i, b in enumerate(blocks) if b.label == REQUEST_BODY)
            blocks.insert(index + 1, previous)

    # Unknown, hand-written blocks keep their place after the block they followed.
    known = set(LABELS)
    result: list[Block] = list(blocks)
    for i, block in enumerate(old.blocks):
        if block.label in known:
            continue
        anchor = next(
            (b.label for b in reversed(old.blocks[:i]) if b.label in known), None
        )
        position = 0
        if anchor is not None:
            match = next((j for j, b in enumerate(result) if b.label == anchor), None)
            position = len(result) if match is None else match + 1
            while position < len(result) and result[position].label not in known:
                position += 1
        result.insert(position, block)
    section.blocks = result
    return section


def merge_block(endpoint: Endpoint, new: Block, old: Block | None) -> Block:
    if old is None:
        return new
    label = new.label
    if label == DESCRIPTION:
        return new if endpoint.description or endpoint.deprecated else _keep(old, new)
    if label == ACCESS:
        return new if endpoint.access else _keep(old, new)
    if label == EXAMPLE_REQUEST:
        return new if endpoint.explicit_example_request else _keep(old, new)
    if label == EXAMPLE_BODY:
        return new if endpoint.explicit_example_body else _keep(old, new)
    if label == EXAMPLE_RESPONSE:
        return new if endpoint.explicit_example_response else _keep(old, new)
    if label == STATUS_CODES:
        return Block(label, merge_status_codes(endpoint.status_codes, old))
    if label in TABLE_LABELS:
        return Block(label, merge_table(label, new, old))
    return new


def _keep(old: Block, new: Block) -> Block:
    return old if old.lines else new


def merge_table(label: str, new: Block, old: Block) -> list[str]:
    """Spec rows win; empty cells are filled from the old row with the same key."""
    headers = HEADERS[label]
    new_rows, _, _ = parse_table(new.lines)
    old_rows, before, after = parse_table(old.lines)
    old_by_name = {r[0]: r for r in old_rows if r and r[0]}
    rows = []
    for row in new_rows:
        previous = old_by_name.get(row[0])
        if previous is not None and len(previous) == len(headers):
            row = [cell or previous[i] for i, cell in enumerate(row)]
        rows.append(row)
    out = [*before, *([""] if before else []), *format_table(headers, rows)]
    if after:
        out += ["", *after]
    return out


def merge_status_codes(rows: list[StatusCode], old: Block) -> list[str]:
    """Hand-curated error codes win over generic defaults for the same HTTP code."""
    old_rows, before, after = parse_table(old.lines)
    old_rows = [(r + ["", "", ""])[:3] for r in old_rows if r and r[0]]
    old_by_code: dict[str, list[list[str]]] = {}
    for r in old_rows:
        old_by_code.setdefault(r[0], []).append(r)

    out_rows: list[list[str]] = []
    by_code: dict[str, list[StatusCode]] = {}
    for row in rows:
        by_code.setdefault(row.code, []).append(row)
    for code, generated in by_code.items():
        previous = old_by_code.get(code)
        if previous and not any(r.explicit for r in generated):
            out_rows.extend(previous)
            continue
        for r in generated:
            cell = escape_cell(r.description)
            if not cell and previous:
                match = next((p for p in previous if p[1] == r.error_code), None)
                cell = match[2] if match else ""
            out_rows.append([r.code, r.error_code, cell])
    for code, previous in old_by_code.items():
        if code not in by_code:
            out_rows.extend(previous)
    out_rows.sort(key=lambda r: (r[0], r[1].lower()))
    out = [*before, *([""] if before else []), *format_table(HEADERS[STATUS_CODES], out_rows)]
    if after:
        out += ["", *after]
    return out
