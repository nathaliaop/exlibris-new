from __future__ import annotations

from highlights_sync.models import BookHighlights, Highlight, format_date_dmy, sanitize_filename
from highlights_sync.renderer import (
    HIGHLIGHTS_END,
    HIGHLIGHTS_START,
    RABBIT_HOLE_END,
    RABBIT_HOLE_START,
    group_highlights_by_chapter,
    render_book_markdown,
    render_rabbit_hole_markdown,
)


def test_format_date_dmy():
    assert format_date_dmy("2000-12-25 14:30:00") == "25/12/2000"
    assert format_date_dmy("2026-12-06T19:30:00Z") == "06/12/2026"
    assert format_date_dmy("2026-01-05") == "05/01/2026"
    assert format_date_dmy("25/12/2000") == "25/12/2000"
    assert format_date_dmy(None) is None


def test_sanitize_filename():
    assert sanitize_filename('Chapter 1: What/Why? "Yes"*') == "Chapter 1 What Why Yes"
    assert sanitize_filename("   ...  ", fallback="Unsorted") == "Unsorted"


def test_render_book_markdown_groups_by_chapter_with_dmy_date_and_books_tag():
    book = BookHighlights(
        book_id="abc",
        title="Die with Zero",
        author="Bill Perkins",
        language="en",
        updated_at="06/12/2026",
        highlights=[
            Highlight(
                text="Line one.\nLine two.",
                note="My takeaway.",
                chapter="Optimize Your Life",
                page=14,
                datetime="2000-12-25 10:15:00",
            ),
            Highlight(
                text="Second highlight.",
                note=None,
                chapter="Invest in Experiences",
                page=45,
                datetime="2000-12-26 11:00:00",
            ),
        ],
    )

    md = render_book_markdown(book, book.highlights)

    assert "tags:\n  - books" in md
    assert 'title: "Die with Zero"' in md
    assert 'author: "Bill Perkins"' in md
    assert 'language: "en"' in md
    assert "# Die with Zero" not in md
    assert "- **Author:**" not in md
    assert "- **Language:**" not in md
    assert "## Optimize Your Life" in md
    assert "## Invest in Experiences" in md
    assert "*25/12/2000 · p. 14*\n> Line one.\n> Line two.\n\n**Note:** My takeaway." in md
    assert "*26/12/2000 · p. 45*\n> Second highlight." in md
    assert HIGHLIGHTS_START in md and HIGHLIGHTS_END in md


def test_render_book_markdown_preserves_user_notes_outside_markers():
    book = BookHighlights(book_id="abc", title="Die with Zero", author="Bill Perkins", updated_at="06/12/2026")
    initial = render_book_markdown(
        book,
        [Highlight(text="Old quote", chapter="Ch 1", datetime="2026-12-01 10:00:00")],
    )
    assert "category:" not in initial
    user_edited = (
        initial.replace('author: "Bill Perkins"', 'author: "Bill Perkins"\ncategory: non-fiction')
        + "\n## My Obsidian Reflections\nLinked to [[Life Goals]].\n"
    )

    updated = render_book_markdown(
        book,
        [Highlight(text="New quote", chapter="Ch 1", datetime="2026-12-06 10:00:00")],
        existing_content=user_edited,
    )

    assert 'category: "non-fiction"' in updated
    assert "> New quote" in updated
    assert "> Old quote" not in updated
    assert "## My Obsidian Reflections" in updated
    assert "Linked to [[Life Goals]]." in updated


def test_render_rabbit_hole_groups_by_book_and_preserves_checked_boxes():
    initial = render_rabbit_hole_markdown(
        [
            (
                "Algoritmos para viver",
                [
                    Highlight(text="índice de Gittins", page=118, datetime="2026-12-07 10:00:00"),
                    Highlight(text="Teoria da Informação", page=203, datetime="2026-12-07 11:00:00"),
                ],
            )
        ],
        updated_at="07/12/2026",
    )
    assert "- [ ] índice de Gittins *(07/12/2026 · p. 118)*" in initial
    assert "## [[Algoritmos para viver]]" in initial
    assert RABBIT_HOLE_START in initial and RABBIT_HOLE_END in initial

    # Simulate user checking off the first item in Obsidian
    checked_by_user = initial.replace("- [ ] índice de Gittins", "- [x] índice de Gittins")
    resynced = render_rabbit_hole_markdown(
        [
            (
                "Algoritmos para viver",
                [
                    Highlight(text="índice de Gittins", page=118, datetime="2026-12-07 10:00:00"),
                    Highlight(text="Teoria da Informação", page=203, datetime="2026-12-07 11:00:00"),
                ],
            )
        ],
        existing_content=checked_by_user,
        updated_at="07/12/2026",
    )
    assert "- [x] índice de Gittins *(07/12/2026 · p. 118)*" in resynced
    assert "- [ ] Teoria da Informação *(07/12/2026 · p. 203)*" in resynced


def test_group_highlights_handles_missing_chapters():
    groups = group_highlights_by_chapter(
        [
            Highlight(text="A", chapter="Intro"),
            Highlight(text="B", chapter=None),
            Highlight(text="C", chapter="Intro"),
        ]
    )
    assert [(name, len(items)) for name, items in groups] == [
        ("Intro", 2),
        ("Unsorted", 1),
    ]
