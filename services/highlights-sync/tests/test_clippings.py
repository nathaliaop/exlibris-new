from __future__ import annotations

from pathlib import Path

from highlights_sync.clippings import parse_clippings_for_obsidian
from highlights_sync.syncer import HighlightsSyncer


def test_parse_clippings_excludes_short_highlights_and_pairs_notes(tmp_path: Path):
    clippings = tmp_path / "My Clippings.txt"
    clippings.write_text(
        "\ufeffDie with Zero (Bill Perkins)\n"
        "- Your Highlight on page 14 | Location 210-211 | Added on Monday, December 25, 2000 10:15:30 PM\n\n"
        "red herring\n"
        "==========\n"
        "Die with Zero (Bill Perkins)\n"
        "- Your Highlight on page 15 | Location 230-240 | Added on Monday, December 25, 2000 10:20:00 PM\n\n"
        "The business of life is the acquisition of memories.\n"
        "==========\n"
        "Die with Zero (Bill Perkins)\n"
        "- Your Note on page 15 | Location 240 | Added on Monday, December 25, 2000 10:21:00 PM\n\n"
        "Core thesis of the book!\n"
        "==========\n"
        "Todo Dia a Mesma Noite (Daniela Arbex)\n"
        "- Seu destaque na página 30 | Posição 410-420 | Adicionado: terça-feira, 26 de dezembro de 2000 14:05:00\n\n"
        "A memória coletiva preserva o que não pode ser esquecido.\n"
        "==========\n",
        encoding="utf-8",
    )

    books = parse_clippings_for_obsidian(clippings, exclude_max_words=3)
    assert len(books) == 2

    die_with_zero = books[0]
    assert die_with_zero.title == "Die with Zero"
    assert die_with_zero.author == "Bill Perkins"
    assert die_with_zero.status == "complete"
    assert die_with_zero.started_at == "25/12/2000"
    assert die_with_zero.finished_at == "25/12/2000"
    assert len(die_with_zero.highlights) == 1
    assert die_with_zero.highlights[0].text == "The business of life is the acquisition of memories."
    assert die_with_zero.highlights[0].note == "Core thesis of the book!"

    vault = tmp_path / "vault"
    syncer = HighlightsSyncer(source_dir=tmp_path / "unused", vault_dir=vault, metadata_lookup=None)
    for b in books:
        syncer.sync_book(b)

    md = (vault / "Exlibris" / "Die with Zero.md").read_text(encoding="utf-8")
    assert "*25/12/2000 · p. 15*" in md
    assert "> The business of life is the acquisition of memories." in md
    assert "**Note:** Core thesis of the book!" in md
    assert "red herring" not in md

    pt_md = (vault / "Exlibris" / "Todo Dia a Mesma Noite.md").read_text(encoding="utf-8")
    assert "*26/12/2000 · p. 30*" in pt_md
