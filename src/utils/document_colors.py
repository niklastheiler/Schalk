"""Accent colours of the program and the documents (Einstellungen > Firmendaten); no PDF library needed."""

DOCUMENT_COLORS = {
    "Nachtblau": "#1E3A5F",
    "Anthrazit": "#374151",
    "Petrol": "#0E5E66",
    "Grün": "#2E6B3A",
    "Bordeaux": "#7A1F2B",
    "Rot": "#B3261E",
}
DEFAULT_DOCUMENT_COLOR = "Nachtblau"


def document_color(name: str) -> str:
    return DOCUMENT_COLORS.get(name) or DOCUMENT_COLORS[DEFAULT_DOCUMENT_COLOR]
