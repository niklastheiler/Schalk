"""
Vehicle data of an invoice or quote (workshops: licence plate, model, year of manufacture, mileage).
All fields are optional; they are frozen with the invoice when it is finalized.
"""
import re
from datetime import date

# Field name -> label (column of Invoice and Quote)
VEHICLE_FIELDS = {
    "vehicle_plate": "Kennzeichen",
    "vehicle_model": "Modell",
    "vehicle_year": "Baujahr",
    "vehicle_mileage": "Kilometerstand",
}
MAX_LENGTH = 60


def format_mileage(mileage: str) -> str:
    """'123456' -> '123.456 km'."""
    return f"{int(mileage):,} km".replace(",", ".") if mileage and mileage.isdigit() else (mileage or "")


def clean_vehicle(values: dict) -> dict:
    """
    The vehicle fields of values, trimmed (plate in capitals, mileage as digits). Missing fields are empty.
    Raises ValueError for a year of manufacture or mileage that is no number.
    """
    cleaned = {}
    for field in VEHICLE_FIELDS:
        cleaned[field] = " ".join(str(values.get(field) or "").split())[:MAX_LENGTH]
    cleaned["vehicle_plate"] = cleaned["vehicle_plate"].upper()
    # Thousands separators and the unit typed out of habit: "123.456 km" is 123456
    mileage = re.sub(r"(?i)\s*km$", "", cleaned["vehicle_mileage"]).replace(".", "").replace(" ", "")
    if mileage and not mileage.isdigit():
        raise ValueError("Der Kilometerstand muss eine ganze Zahl sein, z. B. 123456.")
    cleaned["vehicle_mileage"] = str(int(mileage)) if mileage else ""
    year = cleaned["vehicle_year"]
    if year and not (year.isdigit() and len(year) == 4 and 1886 <= int(year) <= date.today().year + 1):
        raise ValueError("Das Baujahr muss eine vierstellige Jahreszahl sein, z. B. 2019.")
    return cleaned


def vehicle_of(document) -> dict:
    """The vehicle fields of an invoice or quote (empty strings for missing values)."""
    return {field: getattr(document, field, None) or "" for field in VEHICLE_FIELDS}


def has_vehicle(document) -> bool:
    return any(vehicle_of(document).values())


def vehicle_items(document) -> list:
    """[(label, value)] of the filled fields, ready for display."""
    values = vehicle_of(document)
    values["vehicle_mileage"] = format_mileage(values["vehicle_mileage"])
    return [(label, values[field]) for field, label in VEHICLE_FIELDS.items() if values[field]]


def vehicle_text(document) -> str:
    """One line, e.g. 'Fahrzeug: Kennzeichen HH-AB 123, Modell VW Golf, Baujahr 2019, Kilometerstand 123.456 km'."""
    items = vehicle_items(document)
    return "Fahrzeug: " + ", ".join(f"{label} {value}" for label, value in items) if items else ""
