"""
Vehicle data of an invoice or quote (workshops: licence plate, model, year of manufacture, mileage).
All fields are optional; they are frozen with the invoice when it is finalized.
The one description of the fields: the editor row, the PDF box and the e-invoice note are built from it.
"""
import re
from dataclasses import dataclass
from datetime import date
from src.utils.text import fmt_number


@dataclass(frozen=True)
class VehicleField:
    label: str
    placeholder: str
    width: int # share of the row width in the editor and on the PDF


# Column of Invoice and Quote (database.VehicleColumns) -> field
VEHICLE_FIELDS = {
    "vehicle_plate": VehicleField("Kennzeichen", "z. B. HH-AB 1234", 2),
    "vehicle_model": VehicleField("Modell", "z. B. VW Golf VII 1.6 TDI", 4),
    "vehicle_year": VehicleField("Baujahr", "z. B. 2019", 1),
    "vehicle_mileage": VehicleField("Kilometerstand", "z. B. 123.456", 2),
}
MAX_LENGTH = 60


def group_mileage(mileage: str) -> str:
    """'123456' -> '123.456' (other text unchanged)."""
    return fmt_number(int(mileage)) if mileage.isdigit() else mileage


def format_mileage(mileage: str) -> str:
    """'123456' -> '123.456 km'."""
    return f"{group_mileage(mileage)} km" if mileage.isdigit() else mileage


def clean_vehicle(values: dict) -> dict:
    """
    The vehicle fields of values, trimmed (plate in capitals, mileage as digits). Missing fields are empty.
    Raises ValueError for a year of manufacture or mileage that is no number.
    """
    cleaned = {field: " ".join(str(values.get(field) or "").split())[:MAX_LENGTH] for field in VEHICLE_FIELDS}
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
    return {field: getattr(document, field) or "" for field in VEHICLE_FIELDS}


def vehicle_items(document) -> list:
    """[(VehicleField, value)] of the filled fields, ready for display."""
    values = vehicle_of(document)
    values["vehicle_mileage"] = format_mileage(values["vehicle_mileage"])
    return [(spec, values[field]) for field, spec in VEHICLE_FIELDS.items() if values[field]]


def vehicle_text(document) -> str:
    """One line, e.g. 'Fahrzeug: Kennzeichen HH-AB 123, Modell VW Golf, Baujahr 2019, Kilometerstand 123.456 km'."""
    items = vehicle_items(document)
    return "Fahrzeug: " + ", ".join(f"{spec.label} {value}" for spec, value in items) if items else ""
