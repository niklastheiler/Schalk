"""
Vehicle data of an invoice or quote (workshops: licence plate, type/model, vehicle identification number,
date of first registration, insurance number). All fields are optional; they are frozen with the invoice when
it is finalized. The one description of the fields: the editor row, the PDF box and the e-invoice note are built
from it.
"""
import re
from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class VehicleField:
    label: str
    placeholder: str
    width: int # share of the row width in the editor and on the PDF


# Column of Invoice and Quote (database.VehicleColumns) -> field
VEHICLE_FIELDS = {
    "vehicle_plate": VehicleField("Kennzeichen", "z. B. HH-AB 1234", 2),
    "vehicle_model": VehicleField("Typ/Modell", "z. B. VW Golf VII 1.6 TDI", 4),
    "vehicle_vin": VehicleField("Fahrzeug-Ident-Nr.", "17 Zeichen", 4),
    "vehicle_registration": VehicleField("Zulassungsdatum", "TT.MM.JJJJ", 2),
    "vehicle_insurance": VehicleField("Versicherungsnummer", "z. B. 123456789", 3),
}
# Fields of version 1.5 that are no longer entered. Invoices sealed with them keep them, so their hash stays valid.
LEGACY_VEHICLE_FIELDS = ("vehicle_year", "vehicle_mileage")
MAX_LENGTH = 60
VIN_LENGTH = 17


def _registration_date(text: str) -> str:
    """'1.3.2019' -> '01.03.2019'. Raises ValueError for anything that is no date in the past."""
    match = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", text)
    try:
        day = datetime(int(match.group(3)), int(match.group(2)), int(match.group(1))).date() if match else None
    except ValueError:
        day = None
    if not day or day.year < 1886:
        raise ValueError("Das Zulassungsdatum bitte als TT.MM.JJJJ angeben, z. B. 15.03.2019.")
    if day > date.today():
        raise ValueError("Das Zulassungsdatum liegt in der Zukunft.")
    return f"{day:%d.%m.%Y}"


def clean_vehicle(values: dict) -> dict:
    """
    The vehicle fields of values, trimmed (plate and identification number in capitals, date as TT.MM.JJJJ).
    Missing fields are empty. Raises ValueError for an identification number or date that is not valid.
    """
    cleaned = {field: " ".join(str(values.get(field) or "").split())[:MAX_LENGTH] for field in VEHICLE_FIELDS}
    cleaned["vehicle_plate"] = cleaned["vehicle_plate"].upper()
    vin = cleaned["vehicle_vin"].replace(" ", "").upper()
    if vin and not (vin.isalnum() and vin.isascii() and len(vin) <= VIN_LENGTH):
        raise ValueError(f"Die Fahrzeug-Ident-Nr. darf nur Buchstaben und Ziffern enthalten (höchstens {VIN_LENGTH}).")
    cleaned["vehicle_vin"] = vin
    if cleaned["vehicle_registration"]:
        cleaned["vehicle_registration"] = _registration_date(cleaned["vehicle_registration"])
    return cleaned


def vehicle_of(document) -> dict:
    """The vehicle fields of an invoice or quote (empty strings for missing values)."""
    return {field: getattr(document, field) or "" for field in VEHICLE_FIELDS}


def sealed_vehicle(document) -> dict:
    """The filled vehicle fields under their names, including those of version 1.5 (for the hash chain)."""
    return {field: value for field in (*VEHICLE_FIELDS, *LEGACY_VEHICLE_FIELDS) if (value := getattr(document, field))}


def vehicle_items(document) -> list:
    """[(VehicleField, value)] of the filled fields, ready for display."""
    values = vehicle_of(document)
    return [(spec, values[field]) for field, spec in VEHICLE_FIELDS.items() if values[field]]


def vehicle_text(document) -> str:
    """One line, e.g. 'Fahrzeug: Kennzeichen HH-AB 123, Typ/Modell VW Golf, Zulassungsdatum 15.03.2019'."""
    items = vehicle_items(document)
    return "Fahrzeug: " + ", ".join(f"{spec.label} {value}" for spec, value in items) if items else ""
