"""The vocabulary of chapter-like headings, shared by the splitter and hygiene.

Keeping one list means a heading that the splitter accepts is also protected from
being mistaken for a running head when a chapter is cleaned.
"""

from __future__ import annotations

HEADING_WORDS = (
    r"chapter|part|book|act|section|epilogue|prologue|interlude|volume|letter|scene|"
    r"canto|stave|appendix|"
    r"cap[ií]tulo|parte|libro|acto|secci[oó]n|ep[ií]logo|pr[oó]logo|volumen|carta|escena|"
    r"chapitre|partie|livre|acte|épilogue|prologue|volume|lettre|scène|"
    r"kapitel|teil|buch|akt|abschnitt|epilog|nachwort|prolog|vorwort|band|brief|szene|"
    r"capitolo|parte|libro|atto|sezione|epilogo|prologo|volume|lettera|scena|"
    r"livro|ato|se[cç][aã]o|carta|cena|"
    r"hoofdstuk|deel|boek|akte|sectie|epiloog|proloog|brief|"
    r"глава|часть|книга|акт|раздел|эпилог|пролог|том|письмо|сцена|"
    r"rozdzia[łl]|cz[eę][sś][cć]|ksi[eę]ga|sekcja|epilog|prolog|tom|list|"
    r"b[oö]l[uü]m|k[iı]s[iı]m|kitap|perde|son s[oö]z|[oö]ns[oö]z|cilt|mektup|sahne"
)
