"""
Checks for newer versions of the e-invoice validation rules, the Mustang validator (both on Maven Central) and the
schemas of the DATEV XML-Schnittstelle online (DATEV Developer Portal).

    python tools/rule_updates.py            report; exit code 10 if anything is outdated
    python tools/rule_updates.py --update   additionally replace the rule files in src/resources

The versions in use (including the Mustang version and its SHA-1, which the check workflow reads) are
recorded in src/resources/rules.json. Of the DATEV schemas only name and SHA-256 are recorded, the check workflow
downloads them for the tests (tools/datev_schemas.py).
"""
import hashlib
import io
import json
import os
import re
import sys
import urllib.request
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RESOURCES = os.path.join(ROOT, "src", "resources")
RULES_FILE = os.path.join(RESOURCES, "rules.json")
CHECKED = ("en16931", "xrechnung", "mustang", "datev_xsd")
OUTDATED = 10 # distinct from 1, which a crash (e.g. no network) returns
DATEV = "https://developer.datev.de"
MAVEN = "https://repo1.maven.org/maven2"
PHIVE = {
    # rule set: (artifact, path pattern inside the jar, target file)
    "en16931": ("phive-rules-en16931", r"external/schematron/([^/]+)/cii/(?:xslt/)?EN16931-CII-validation\.xslt",
                os.path.join("en16931", "EN16931-CII-validation.xslt")),
    "xrechnung": ("phive-rules-xrechnung", r"external/schematron/([^/]+)/XRechnung-CII-validation\.xslt",
                  os.path.join("xrechnung", "XRechnung-CII-validation.xslt")),
}


def _get(url: str) -> bytes:
    # Maven Central rejects the default Python user agent (HTTP 429)
    request = urllib.request.Request(url, headers={"User-Agent": "Schalk-rule-update-check"})
    # bandit B310: only the fixed https URLs of this file are opened
    with urllib.request.urlopen(request, timeout=120) as response:  # nosec B310
        return response.read()


def latest_release(group: str, artifact: str) -> str:
    metadata = _get(f"{MAVEN}/{group.replace('.', '/')}/{artifact}/maven-metadata.xml").decode()
    return re.search(r"<release>([^<]+)</release>", metadata).group(1)


def _version_key(version: str) -> tuple:
    return tuple(int(part) if part.isdigit() else -1 for part in re.split(r"[.\-]", re.sub(r"[a-z]+$", "", version)))


def newest_rules(artifact: str, phive_version: str, pattern: str):
    """(rule version, xslt bytes) of the newest rule set inside a phive rules jar."""
    jar = zipfile.ZipFile(io.BytesIO(_get(
        f"{MAVEN}/com/helger/phive/rules/{artifact}/{phive_version}/{artifact}-{phive_version}.jar")))
    found = {m.group(1): name for name in jar.namelist() if (m := re.fullmatch(pattern, name))}
    version = max(found, key=_version_key)
    return version, jar.read(found[version])


def datev_archive(name: str) -> bytes:
    return _get(f"{DATEV}/assets/{name}")


def latest_datev_archive() -> str:
    """Name of the schema archive the portal offers, e.g. XSD_3c866dbe96.zip (a new content gets a new name)."""
    page = _get(f"{DATEV}/mediator/strapi/file-formats/slug/datev-xml-interface-online").decode()
    names = set(re.findall(r"/assets/(XSD_\w+\.zip)", page))
    if len(names) != 1:
        raise ValueError(f"Schema-Archiv auf der DATEV-Seite nicht eindeutig: {sorted(names)}")
    return names.pop()


def main(update: bool) -> int:
    with open(RULES_FILE, encoding="utf-8") as f:
        current = json.load(f)
    latest = dict(current)
    files = {}
    latest["phive_rules"] = latest_release("com.helger.phive.rules", "phive-rules-xrechnung")
    for name, (artifact, pattern, target) in PHIVE.items():
        latest[name], files[target] = newest_rules(artifact, latest["phive_rules"], pattern)
    latest["mustang"] = latest_release("org.mustangproject", "Mustang-CLI")
    mustang_sha1 = None
    if latest["mustang"] != current["mustang"]:
        mustang_sha1 = _get(f"{MAVEN}/org/mustangproject/Mustang-CLI/{latest['mustang']}/"
                            f"Mustang-CLI-{latest['mustang']}.jar.sha1").decode().split()[0].lower()
    try:
        latest["datev_xsd"] = latest_datev_archive()
        if latest["datev_xsd"] != current["datev_xsd"]:
            latest["datev_xsd_sha256"] = hashlib.sha256(datev_archive(latest["datev_xsd"])).hexdigest()
    except (OSError, ValueError) as e:
        # No documented interface of the portal: a change there must not hold back the e-invoice rules.
        # "::warning::" makes the line visible in the summary of the workflow run.
        latest["datev_xsd"] = current["datev_xsd"]
        print(f"::warning::DATEV-Schemas konnten nicht geprüft werden: {e}")

    outdated = [key for key in CHECKED if latest[key] != current[key]]
    for key in CHECKED:
        marker = "NEU" if key in outdated else "ok "
        print(f"{marker}  {key:10} eingebaut {current[key]:18} aktuell {latest[key]}")
    if not outdated:
        return 0
    if update:
        for target, data in files.items():
            with open(os.path.join(RESOURCES, target), "wb") as f:
                f.write(data)
        current.update({key: latest[key] for key in ("phive_rules", *CHECKED, "datev_xsd_sha256")})
        if mustang_sha1:
            current["mustang_sha1"] = mustang_sha1
        with open(RULES_FILE, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=2)
            f.write("\n")
        print("Regelwerke aktualisiert. Danach die Tests und die E-Rechnungs-Prüfung laufen lassen.")
    return OUTDATED


if __name__ == "__main__":
    sys.exit(main("--update" in sys.argv[1:]))
