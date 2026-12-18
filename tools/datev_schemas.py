"""
Downloads the schemas of the DATEV XML-Schnittstelle online from the DATEV Developer Portal into build/datev_xsd.

    python tools/datev_schemas.py

They are only needed to test the DATEV export and are neither part of the repository nor of the program: DATEV does
not allow passing them on (Nutzungsbedingungen, E.2.3). Archive name and SHA-256 are recorded in rules.json.
"""
import hashlib
import io
import json
import os
import sys
import zipfile

from rule_updates import ROOT, RULES_FILE, datev_archive

TARGET = os.path.join(ROOT, "build", "datev_xsd")


def main() -> int:
    with open(RULES_FILE, encoding="utf-8") as f:
        rules = json.load(f)
    data = datev_archive(rules["datev_xsd"])
    if hashlib.sha256(data).hexdigest() != rules["datev_xsd_sha256"]:
        print(f"{rules['datev_xsd']}: Prüfsumme stimmt nicht")
        return 1
    os.makedirs(TARGET, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if name.lower().endswith(".xsd"):
                with open(os.path.join(TARGET, os.path.basename(name)), "wb") as f:
                    f.write(archive.read(name))
    print(f"{rules['datev_xsd']} nach {TARGET} entpackt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
