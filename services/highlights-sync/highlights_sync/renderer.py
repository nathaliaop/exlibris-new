from __future__ import annotations

import re
from collections import OrderedDict
from datetime import datetime, timezone

from .models import BookHighlights, Highlight, format_date_dmy, sanitize_filename

HIGHLIGHTS_START = "<!-- exlibris:highlights:start -->"
HIGHLIGHTS_END = "<!-- exlibris:highlights:end -->"
RABBIT_HOLE_START = "<!-- exlibris:rabbithole:start -->"
RABBIT_HOLE_END = "<!-- exlibris:rabbithole:end -->"

_FRONTMATTER_RE = re.compile(r"\A---\n.*?\n---\n?", re.DOTALL)
_CHECKED_ITEM_RE = re.compile(r"^- \[[xX]\]\s+(.+?)(?:\s+\*\([^)]*\)\*)?\s*$")


def _yaml_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{escaped}"'


def _render_frontmatter(
    fields: list[tuple[str, str | int | None]],
    tags: list[str] | None = None,
) -> str:
    lines = ["---"]
    for key, value in fields:
        if isinstance(value, int) and not isinstance(value, bool):
            lines.append(f"{key}: {value}")
        elif value is not None and value != "":
            lines.append(f"{key}: {_yaml_quote(str(value))}")
    if tags:
        lines.append("tags:")
        for tag in tags:
            lines.append(f"  - {tag}")
    lines.append("---")
    return "\n".join(lines)


def extract_frontmatter_year(content: str | None) -> int | None:
    """Extract an existing `year:` property from YAML frontmatter, if present."""
    if not content:
        return None
    m = _FRONTMATTER_RE.match(content)
    if not m:
        return None
    ym = re.search(r"^year:\s*\"?(\d{4})\"?\s*$", m.group(0), re.MULTILINE)
    return int(ym.group(1)) if ym else None


def _unquoted(value: str) -> str:
    value = value.strip()
    if len(value) > 1 and value[0] == value[-1] == '"':
        return re.sub(r'\\(["\\])', r"\1", value[1:-1]).strip()
    return value.strip('"').strip("'").strip()


def extract_frontmatter_str(content: str | None, key: str) -> str | None:
    """Extract an existing string property from YAML frontmatter, if present."""
    if not content:
        return None
    m = _FRONTMATTER_RE.match(content)
    if not m:
        return None
    km = re.search(rf"^{re.escape(key)}:\s*(.+?)\s*$", m.group(0), re.MULTILINE)
    if not km:
        return None
    return _unquoted(km.group(1)) or None


def _merge_managed_block(
    frontmatter: str,
    managed_body: str,
    start_marker: str,
    end_marker: str,
    existing_content: str | None,
) -> str:
    new_block = f"{start_marker}\n{managed_body}\n{end_marker}"
    if not existing_content:
        return f"{frontmatter}\n\n{new_block}\n"

    body = _FRONTMATTER_RE.sub("", existing_content, count=1).lstrip("\n")
    start_idx = body.find(start_marker)
    end_idx = body.find(end_marker)
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        before = body[:start_idx].rstrip("\n")
        after = body[end_idx + len(end_marker) :].lstrip("\n")
        parts = [frontmatter]
        if before:
            parts.append(before)
        parts.append(new_block)
        if after:
            parts.append(after.rstrip("\n"))
        return "\n\n".join(parts) + "\n"

    preserved = body.strip()
    if preserved:
        return f"{frontmatter}\n\n{new_block}\n\n{preserved}\n"
    return f"{frontmatter}\n\n{new_block}\n"


def has_user_content_outside_markers(
    content: str,
    start_marker: str = HIGHLIGHTS_START,
    end_marker: str = HIGHLIGHTS_END,
) -> bool:
    body = _FRONTMATTER_RE.sub("", content, count=1).strip()
    start_idx = body.find(start_marker)
    end_idx = body.find(end_marker)
    if start_idx == -1 or end_idx == -1 or end_idx <= start_idx:
        return bool(body)
    before = body[:start_idx].strip()
    after = body[end_idx + len(end_marker) :].strip()
    return bool(before or after)


def cut_block(content: str, start_marker: str, end_marker: str) -> tuple[str, str] | None:
    """What is before and after a block, or None without one."""
    start = content.find(start_marker)
    end = content.find(end_marker)
    if start == -1 or end < start:
        return None
    return content[:start], content[end + len(end_marker) :]


def has_words(content: str) -> bool:
    """Whether a note has anything besides its properties."""
    return bool(_FRONTMATTER_RE.sub("", content, count=1).strip())


_NUMBERS = ("year", "pages")


def set_properties(content: str, properties: dict[str, str | None]) -> str:
    """The note with these properties, the others untouched. None leaves one as it is."""
    match = _FRONTMATTER_RE.match(content)
    if not match:
        return content
    lines = match.group(0).rstrip("\n").split("\n")
    for key, value in properties.items():
        if value is None:
            continue
        line = f"{key}: {value if key in _NUMBERS else _yaml_quote(value)}"
        at = next((i for i, old in enumerate(lines) if old.startswith(f"{key}:")), None)
        if at is None:
            tags = next((i for i, old in enumerate(lines) if old.startswith("tags:")), len(lines) - 1)
            lines.insert(tags, line)
        elif _unquoted(lines[at].split(":", 1)[1]) != value:
            lines[at] = line
    return "\n".join(lines) + "\n" + content[match.end() :]


_META_LINE = re.compile(r"^\*(?:\d{2}/\d{2}/\d{4})?(?: · )?(?:p\. .+?|\d+:\d\d)?\*$")
_SECTION = re.compile(r"^## ")


def _squeeze(text: str) -> str:
    return re.sub(r"\W+", "", text.casefold())


def count_quotes(content: str) -> int:
    lines = content.split("\n")
    return sum(line.startswith(">") and not (i and lines[i - 1].startswith(">")) for i, line in enumerate(lines))


def drop_old_quotes(content: str, quotes: list[Highlight], everything: bool) -> str:
    """The note without the quotes exlibris once wrote loose in it, before it kept them in a block.

    Only passages shelf has are taken out, unless `everything` says shelf already read this note: then the ones it
    lacks were repeats, or were corrected or removed there. Callouts and all other text are yours, and stay.
    """
    match = _FRONTMATTER_RE.match(content)
    head, body = (match.group(0), content[match.end() :]) if match else ("", content)
    known = {_squeeze(hl.text) for hl in quotes}
    block = cut_block(body, HIGHLIGHTS_START, HIGHLIGHTS_END)
    kept_block = ""
    if block is not None:
        kept_block = body[len(block[0]) : len(body) - len(block[1])]
        body = f"{block[0]}\0{block[1]}"
    lines = body.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        start = i
        if _META_LINE.match(lines[i].strip()) and len(lines[i].strip()) > 2 and i + 1 < len(lines) and lines[i + 1].startswith(">"):
            i += 1
        if not lines[i].startswith(">"):
            out.append(lines[start])
            i = start + 1
            continue
        end = i
        while end < len(lines) and lines[end].startswith(">"):
            end += 1
        text = "\n".join(re.sub(r"^> ?", "", line) for line in lines[i:end])
        mine = text.startswith("[!") or not (everything or _squeeze(text) in known)
        # Its note, under it.
        if end + 1 < len(lines) and not lines[end].strip() and lines[end + 1].startswith("**Note:**"):
            end += 2
            while end < len(lines) and lines[end].strip() and not _META_LINE.match(lines[end].strip()) and lines[end].strip() != "---":
                end += 1
        if mine:
            out.extend(lines[start:end])
        else:
            # The line between two quotes goes with the quote above it.
            after = end
            while after < len(lines) and not lines[after].strip():
                after += 1
            if after < len(lines) and lines[after].strip() == "---":
                end = after + 1
        i = end
    # A chapter with nothing left under it.
    left = [
        line
        for n, line in enumerate(out)
        if not (_SECTION.match(line) and next((x for x in out[n + 1 :] if x.strip()), "## ").startswith("## "))
    ]
    rest = re.sub(r"\n{3,}", "\n\n", "\n".join(left)).strip("\n").replace("\0", kept_block)
    return f"{head}\n{rest}\n" if rest else head


def render_from_shelf(
    title: str,
    author: str | None,
    shelf_id: str,
    reader_id: str | None,
    quotes: list[Highlight],
    existing_content: str | None,
) -> str:
    """The note with exactly shelf's quotes in its block."""
    base = existing_content if existing_content and _FRONTMATTER_RE.match(existing_content) else None
    if base is None:
        base = _render_frontmatter([("title", title), ("author", author)], tags=["books"]) + "\n" + (existing_content or "")
    base = set_properties(base, {"title": title, "author": author, "shelf_id": shelf_id, "book_id": reader_id})
    match = _FRONTMATTER_RE.match(base)
    assert match is not None
    return _merge_managed_block(
        frontmatter=match.group(0).rstrip("\n"),
        managed_body=_render_sections(quotes),
        start_marker=HIGHLIGHTS_START,
        end_marker=HIGHLIGHTS_END,
        existing_content=base,
    )


def group_highlights_by_chapter(
    highlights: list[Highlight],
    unnamed: str = "Unsorted",
) -> list[tuple[str, list[Highlight]]]:
    """Group highlights by chapter in order of first appearance."""
    grouped: OrderedDict[str, list[Highlight]] = OrderedDict()
    for hl in highlights:
        chapter_name = hl.chapter or unnamed
        grouped.setdefault(chapter_name, []).append(hl)
    return list(grouped.items())


def _place(page: int | str) -> str:
    """A page, or how far into an audiobook, which shelf writes as 1:05."""
    return str(page) if re.fullmatch(r"\d+:\d\d", str(page)) else f"p. {page}"


def _render_single_highlight(hl: Highlight) -> str:
    lines: list[str] = []
    meta_parts: list[str] = []
    date_str = format_date_dmy(hl.datetime)
    if date_str:
        meta_parts.append(date_str)
    if hl.page is not None and str(hl.page).strip():
        meta_parts.append(_place(hl.page))
    if meta_parts:
        lines.append(f"*{' · '.join(meta_parts)}*")

    for quote_line in hl.text.splitlines():
        lines.append(f"> {quote_line}" if quote_line.strip() else ">")

    if hl.note:
        lines.append("")
        lines.append(f"**Note:** {hl.note}")

    return "\n".join(lines)


def _render_sections(highlights: list[Highlight]) -> str:
    return "\n\n".join(
        f"## {chapter}\n\n" + "\n\n---\n\n".join(_render_single_highlight(hl) for hl in items)
        for chapter, items in group_highlights_by_chapter(highlights)
    )


def render_book_markdown(
    book: BookHighlights,
    highlights: list[Highlight],
    existing_content: str | None = None,
    managed: bool = True,
) -> str:
    """Render a single Markdown file per book with chapter headings."""
    year = book.year if book.year is not None else extract_frontmatter_year(existing_content)
    category = extract_frontmatter_str(existing_content, "category") or book.category
    frontmatter = _render_frontmatter(
        [
            ("title", book.title),
            ("author", book.author),
            ("year", year),
            ("language", book.language),
            ("category", category),
            ("pages", book.pages),
            ("status", book.status),
            ("started_at", book.started_at),
            ("finished_at", book.finished_at),
            ("reading_time", book.reading_time),
            ("updated_at", book.updated_at),
        ],
        tags=["books"],
    )

    managed_body = _render_sections(highlights)
    if not managed:
        return f"{frontmatter}\n\n{managed_body}\n"

    return _merge_managed_block(
        frontmatter=frontmatter,
        managed_body=managed_body,
        start_marker=HIGHLIGHTS_START,
        end_marker=HIGHLIGHTS_END,
        existing_content=existing_content,
    )


def checked_items(existing_content: str | None) -> set[str]:
    if not existing_content:
        return set()
    checked: set[str] = set()
    for line in existing_content.splitlines():
        m = _CHECKED_ITEM_RE.match(line.strip())
        if m:
            checked.add(m.group(1).strip().lower())
    return checked


def render_rabbit_hole_markdown(
    books_items: list[tuple[str, list[Highlight]]],
    existing_content: str | None = None,
    updated_at: str | None = None,
) -> str:
    """Render the central Rabbit Hole.md checklist grouped by ## [[Book Title]].

    Preserves `[x]` checkmarks for items the user has already ticked off in Obsidian.
    """
    date_now = updated_at or datetime.now(tz=timezone.utc).strftime("%d/%m/%Y")
    frontmatter = _render_frontmatter(
        [
            ("title", "Rabbit Hole"),
            ("updated_at", date_now),
        ]
    )

    checked_keys = checked_items(existing_content)
    return _render_checklist(
        frontmatter,
        [(f"[[{stem}]]", [(hl, one_line(hl.text).lower() in checked_keys) for hl in items]) for stem, items in books_items],
        existing_content,
    )


def render_rabbit_hole_from_shelf(books_items: list[tuple[str, list[tuple[Highlight, bool]]]], existing_content: str | None) -> str:
    """The same checklist, ticked as it is in shelf."""
    frontmatter = _render_frontmatter([("title", "Rabbit Hole"), ("shelf_id", "rabbit-hole")])
    return _render_checklist(frontmatter, [(f"[[{sanitize_filename(title)}|{title}]]", items) for title, items in books_items], existing_content)


def one_line(text: str) -> str:
    return " ".join(text.splitlines()).strip()


def _render_checklist(frontmatter: str, books_items: list[tuple[str, list[tuple[Highlight, bool]]]], existing_content: str | None) -> str:
    sections: list[str] = ["# Rabbit Hole"]
    for heading, items in books_items:
        if not items:
            continue
        lines = [f"## {heading}"]
        for hl, done in items:
            clean_text = one_line(hl.text)
            box = "x" if done else " "
            meta_parts: list[str] = []
            date_str = format_date_dmy(hl.datetime)
            if date_str:
                meta_parts.append(date_str)
            if hl.page is not None and str(hl.page).strip():
                meta_parts.append(_place(hl.page))
            suffix = f" *({' · '.join(meta_parts)})*" if meta_parts else ""
            lines.append(f"- [{box}] {clean_text}{suffix}")
            if hl.note:
                lines.append(f"  - **Note:** {hl.note}")
        sections.append("\n".join(lines))

    if len(sections) == 1:
        sections.append("*No rabbit hole items yet.*")

    managed_body = "\n\n".join(sections)
    return _merge_managed_block(
        frontmatter=frontmatter,
        managed_body=managed_body,
        start_marker=RABBIT_HOLE_START,
        end_marker=RABBIT_HOLE_END,
        existing_content=existing_content,
    )
