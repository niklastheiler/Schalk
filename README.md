# Schalk

Rechnungs- und Buchhaltungsprogramm für kleine Unternehmen unter **Windows 11** (ab Version 24H2): Kundenrechnungen als E-Rechnung (ZUGFeRD/XRechnung), Angebote, Mahnungen, Kassenbuch, Eingangsrechnungen, Kunden und Auswertung. Die Datenhaltung ist GoBD-orientiert.

## Installation

Unter [Releases](https://github.com/niklastheiler/Schalk/releases) das aktuelle `Schalk-Setup-vX.Y.exe` herunterladen und ausführen. Es installiert Schalk nach `C:\Programme\Schalk` (Administratorrechte nötig), legt eine Verknüpfung im Startmenü und auf Wunsch auf dem Desktop an und lässt sich unter „Apps & Features“ wieder deinstallieren. Eine Python-Installation ist nicht nötig. Was sich zwischen den Versionen geändert hat, steht im [Changelog](CHANGELOG.md).

Die Daten liegen getrennt vom Programm in `%LOCALAPPDATA%\Schalk`. Installation, Updates und Deinstallation lassen sie unberührt.

### Automatische Updates

Ab Version 1.2 prüft Schalk bei jedem Start im Hintergrund, ob es auf GitHub ein neueres Release gibt. Ist eines da, erscheint ein kurzer Hinweis, und das neue Setup wird im Hintergrund heruntergeladen und per SHA-256 geprüft. Danach fragt Schalk, ob es jetzt neu starten soll. Beim Neustart (oder sonst beim nächsten Schließen) wird zuerst die Datenbank nach `%LOCALAPPDATA%\Schalk\backups` gesichert (die letzten 5 Sicherungen bleiben), dann läuft das Setup still, Windows fragt dabei einmal nach der Berechtigung, und die neue Version startet. Lehnt man die Abfrage ab, bleibt alles unverändert und das Update wird beim nächsten Start erneut angeboten. Unter Einstellungen → Sicherheit & GoBD → „Nach Update suchen“ lässt sich die Prüfung auch von Hand starten; das Ergebnis (aktuell, Update gefunden oder Fehler) wird angezeigt. Beim Start aus dem Quellcode wird nichts aktualisiert.

## Start aus dem Quellcode

Voraussetzung: **Python 3.15** (64 Bit) von python.org.

```powershell
git clone https://github.com/niklastheiler/Schalk.git
cd Schalk
py -3.15 -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py
```

## Programm als EXE bauen

```powershell
build.bat
```

Das Skript legt eine virtuelle Umgebung an, führt die Tests aus und erzeugt `dist\Schalk\Schalk.exe`. Das Setup baut der Release-Workflow daraus mit Inno Setup (`installer/schalk.iss`).

## Neue Version veröffentlichen

1. Version und Changelog vorbereiten, z. B. für ein Patch-Release nach einem Sicherheitsupdate:
   ```powershell
   python tools/bump_version.py 1.1.1 "Sicherheitsupdate: cryptography 50.0.1"
   ```
   Das setzt `APP_VERSION` in `src/version.py` und legt den Abschnitt in `CHANGELOG.md` an (jeder Text wird ein Eintrag). Die neue Version muss größer sein als die aktuelle.
2. Nach dem Merge auf `main` unter GitHub → Actions → Release → „Run workflow“ starten (oder einen Tag pushen, z. B. `git tag v1.1` und `git push origin v1.1`).
3. Der Workflow `.github/workflows/release.yml` führt zuerst die komplette E-Rechnungs-Prüfung aus (Tests und Mustang-Validator für alle Steuerfälle). Nur wenn sie besteht, baut er die EXE unter Windows (inklusive Tests) und startet sie im Selbsttest (`Schalk.exe --selbsttest`): Die fertige EXE legt in einem temporären Ordner eine Rechnung an, prüft ZUGFeRD und XRechnung und erstellt ein Backup. So fallen Dateien auf, die beim Bauen nicht mit eingepackt wurden. Danach baut er das Setup, testet es mit einer stillen Installation und Deinstallation und veröffentlicht das Release mit Setup und Changelog-Abschnitt.

## Datenablage und Sicherheit

| Was | Wo |
|---|---|
| Datenbank (verschlüsselt) | `%LOCALAPPDATA%\Schalk\schalk.enc.db` |
| Schlüssel (Windows-DPAPI) | `%LOCALAPPDATA%\Schalk\schalk.key` |
| Archivierte Rechnungen, Mahnungen, Belege, Eingangsrechnungen | `%LOCALAPPDATA%\Schalk\app_data`, `...\assets` |
| Protokoll | `%LOCALAPPDATA%\Schalk\schalk.log` (Abstürze zusätzlich in `absturz.log`) |
| Sicherungen vor Updates | `%LOCALAPPDATA%\Schalk\backups` |

- Die Datenbank liegt nur im Arbeitsspeicher entschlüsselt vor. Auf der Festplatte steht ausschließlich die verschlüsselte Datei, sie wird im Hintergrund atomar geschrieben.
- Der Schlüssel ist per DPAPI an das Windows-Benutzerkonto gebunden, deshalb gibt es keinen Passwort-Dialog. **Bei einer Neuinstallation von Windows oder einem PC-Wechsel sind die Daten nur über ein Backup wiederherstellbar.** Backups (Einstellungen → Sicherheit & GoBD) sind eine einzelne `.backup`-Datei mit Datenbank und allen archivierten Dokumenten. Sie lässt sich ohne Passwort auf jedem PC und unter jedem Windows-Benutzer einspielen, die archivierten Dokumente werden dort wiedergefunden. Eine beschädigte oder unvollständige Datei wird erkannt. Weil sie alle Geschäftsdaten unverschlüsselt enthält, gehört sie an einen sicheren Ort. Backups von Versionen vor 1.3.1 (mit Backup-Passwort) lassen sich nicht mehr einspielen. Das Backup entsteht im Hintergrund, man kann währenddessen weiterarbeiten.
- **Automatisches Backup** (Einstellungen → Sicherheit & GoBD, Ordner wählen): Bei jedem Schließen speichert Schalk ein vollständiges Backup, eine Datei pro Tag (`Schalk_<Computer>_<Datum>.backup`). Aufbewahrt werden die letzten 30 Tage, dazu das jeweils letzte Backup der vergangenen 12 Monate und jedes abgeschlossenen Jahres (diese werden nie gelöscht). Fehlt das Backup von heute (z. B. weil der PC zu früh ausgeschaltet wurde), wird es im laufenden Betrieb nachgeholt. Ist der Ordner nicht erreichbar, meldet Schalk das.
- Lässt sich die Datenbank beim Start nicht öffnen (z. B. auf einem neuen PC ohne eingespieltes Backup), bietet Schalk an, mit einer leeren Datenbank zu starten. Die bisherigen Dateien werden dabei nicht gelöscht, sondern umbenannt (`….defekt-Datum`). Danach das Backup einspielen.
- Mit der Umgebungsvariable `SCHALK_DATA_DIR` lässt sich ein anderer Datenordner festlegen.
- Das Programm lässt sich nur einmal gleichzeitig starten.

## E-Rechnung

**Ausgang.** Jede festgeschriebene Rechnung wird als **ZUGFeRD/Factur-X (Profil EN 16931)** erzeugt: ein PDF/A-3 mit eingebettetem XML und eingebetteten Schriften. Vor dem Festschreiben wird geprüft:
- die Pflichtangaben nach § 14 UStG
- die Regeln der EN 16931 (offizielles Schematron, über Saxon-HE)

Zusätzlich lässt sich jede Rechnung als **XRechnung 3.0 (CII)** exportieren. Das ist Pflicht für Behörden, die Leitweg-ID wird im Kundenstamm als Käuferreferenz eingetragen.

**Gestaltung.** Rechnungen, Angebote und Mahnungen sind nach DIN 5008 aufgebaut: Die Anschrift passt ins Fenster eines DL- oder C5/6-Umschlags, rechts daneben stehen Nummer, Datum, Kundennummer und Ansprechpartner, Falz- und Lochmarken sind eingezeichnet. Jede Seite hat eine Fußzeile mit Firmen-, Kontakt-, Bank- und Steuerdaten und „Seite x von y“. Logo und Farbe werden unter Einstellungen > Firmendaten gewählt; die Farbe gilt auch für das Programm selbst. Entwürfe tragen das Wasserzeichen „ENTWURF“.

**Leistungsdatum.** Statt eines einzelnen Leistungsdatums lässt sich ein Leistungszeitraum angeben (z. B. bei Wartung, Miete oder Projekten). Er erscheint auf der Rechnung und in der E-Rechnung (Abrechnungszeitraum, BG-14).

**Eingang.** Unter Lieferanten- bzw. Sonstige Rechnungen werden XRechnung (CII und UBL) und ZUGFeRD-PDFs eingelesen. Betrag, Datum, Lieferant und Rechnungsnummer werden übernommen und die Rechnung lesbar angezeigt. Die Originaldatei wird unverändert archiviert.

**Steuerfälle.** Pro Position sind 19 %, 7 % oder 0 % möglich. Bei 0 % ist ein Befreiungsgrund Pflicht, z. B. § 19 UStG, § 13b (Reverse Charge), § 4 Nr. 1b oder § 4 Nr. 1a. Für Kleinunternehmer gibt es eine eigene Einstellung.

## GoBD

- Rechnungen erhalten ihre lückenlose Nummer erst beim Festschreiben. Danach sind sie unveränderbar und werden nur per Stornorechnung korrigiert.
- Rechnungen und Kassenbuch sind über SHA-256-Hash-Ketten gesichert. Archivierte Dateien sind schreibgeschützt und mit Hash gespeichert.
- Kassenbucheinträge sind zunächst Entwürfe und lassen sich bearbeiten oder löschen. Mit „Festschreiben“ erhalten sie ihre Belegnummer und kommen in die Hash-Kette. Danach werden sie nur noch per Gegenbuchung storniert. Der Kassenbestand darf an keinem Tag negativ werden, auch nicht durch rückdatierte Buchungen. Eingangsrechnungen werden storniert, nie gelöscht. Wird dieselbe Rechnung (gleiche Datei oder gleicher Lieferant mit gleicher Rechnungsnummer) ein zweites Mal hochgeladen, fragt Schalk nach.
- „Als bezahlt markieren“ erfasst die Zahlung mit ihrem Datum (Spalte „Bezahlt am“). Teilzahlungen gibt es nicht. Eine Rücklastschrift (Status zurück auf „Offen“) wird als negative Zahlung gebucht, Zahlungen werden nie geändert oder gelöscht. Eine Bareinnahme im Kassenbuch kann einer Rechnung des laufenden Monats zugeordnet werden; beim Festschreiben des Kassenbuchs wird die Rechnung automatisch bezahlt. Versandte Mahnungen werden schreibgeschützt archiviert.
- Jede Aktion, auch jede Änderung an Kunden und Firmendaten, wird mit dem Windows-Benutzer protokolliert (Verlauf). Der Verlauf ist ebenfalls hash-verkettet. Beim Start und unter Einstellungen → Sicherheit & GoBD wird die Integrität geprüft: Hash-Ketten, lückenlose Rechnungs- und Belegnummern, Zahlungen und alle archivierten Dateien.
- **DATEV Export**: eine ZIP-Datei nach der DATEV XML-Schnittstelle online für Ausgangsrechnungen, Eingangsrechnungen, Kasse und Sonstige, mit Belegen und Buchungsdaten. Hochgeladen wird sie mit „DATEV Belegtransfer“, Konten ergänzt der Steuerberater.
- **Kontoauszüge**: PDF-Kontoauszüge hochladen; Ein- und Ausgänge werden ausgelesen (Layout der Sparkasse), gegen den Kontostand geprüft und in der Auswertung pro Monat gezeigt. Das Konto (IBAN) wird erkannt und lässt sich vor dem Speichern korrigieren; überschneidet sich der Zeitraum mit einem Auszug, dessen Konto unbekannt ist, fragt Schalk nach. Der Kontoauszug geht mit dem DATEV Export ans Steuerbüro.
- **GoBD-Datenexport** für die Betriebsprüfung (Einstellungen → Sicherheit & GoBD): alle steuerrelevanten Tabellen als CSV mit `index.xml` nach dem Beschreibungsstandard der Finanzverwaltung, auf Wunsch mit allen Belegen.
- Erhaltene E-Rechnungen (CII) werden beim Hochladen gegen die EN-16931-Regeln geprüft. Profile, die keine E-Rechnung sind (MINIMUM, BASIC WL), werden gemeldet.
- Verfahrensdokumentation (technischer Teil): [`docs/VERFAHRENSDOKUMENTATION.md`](docs/VERFAHRENSDOKUMENTATION.md). Prüf- und Abnahmebericht: [`docs/AUDIT.md`](docs/AUDIT.md). Die organisatorischen Teile der Verfahrensdokumentation ergänzt der Anwender.

## Prüfregeln aktuell halten

Die offiziellen Prüfregeln (CEN EN 16931, KoSIT XRechnung) liegen unter `src/resources`, ihre Versionen stehen in `src/resources/rules.json`. Der wöchentliche Workflow `.github/workflows/weekly-updates.yml` prüft, ob es neuere Versionen gibt (auch des Mustang-Validators und der DATEV-Schemas). Er übernimmt sie auf einem eigenen Branch, lässt dort die vollständige Prüfung laufen und mergt nur, wenn sie grün ist; danach veröffentlicht er automatisch ein neues Release. Schlägt die Prüfung fehl, bleibt der Pull Request mit einem Hinweis offen. Von Hand aktualisiert wird mit:

```powershell
python tools/rule_updates.py --update
```

## Abhängigkeiten

Dependabot schlägt wöchentlich Updates der Python-Pakete und GitHub-Actions als gebündelte PRs vor (`.github/dependabot.yml`). Neue Versionen schlägt er erst 7 Tage nach ihrem Erscheinen vor (`cooldown`), damit fehlerhafte oder kompromittierte Releases meist schon zurückgezogen sind; Sicherheitsupdates kommen ohne Wartezeit. Die PySide6-Pakete werden immer gemeinsam aktualisiert, weil ihre Versionen exakt übereinstimmen müssen; PySide6-Fluent-Widgets und PySideSix-Frameless-Window sind in derselben Gruppe (Oberfläche). Jeder Update-PR durchläuft die Tests und die E-Rechnungs-Prüfung. Der wöchentliche Workflow (`.github/workflows/weekly-updates.yml`) mergt grüne Update-PRs automatisch und veröffentlicht danach ein Release, auch bei Updates der Oberfläche (PySide6, PySide6-Fluent-Widgets). Die automatischen Tests decken die Oberfläche nur teilweise ab; nach einem solchen Update lohnt sich ein kurzer Blick auf das neue Release.

## Tests und Qualitätsprüfung

```powershell
pip install -r requirements-dev.txt
python -m pytest tests
```

Jeder Pull Request und jedes Release durchläuft `.github/workflows/einvoice-check.yml`:
- Job `quality`: Lint (pyflakes), statische Sicherheitsanalyse (bandit, ab mittlerem Schweregrad) und bekannte Sicherheitslücken aller gepinnten Abhängigkeiten (pip-audit). Die Werkzeuge stehen in `requirements-ci.txt`.
- Job `check` (Windows): alle Tests und die unabhängige Validierung der E-Rechnungen aller Steuerfälle mit Mustang (inklusive PDF/A-3 über veraPDF).

`python tools/benchmark.py` misst die Kernabläufe (Festschreiben, E-Rechnungsprüfung, PDF, Speichern, Integritätsprüfung) in einem temporären Datenordner.

## Autor

Niklas Theiler. Die Version steht in `src/version.py` und unter Einstellungen → Sicherheit & GoBD → Über Schalk.

## Lizenz

Der Quellcode von Schalk steht unter der [MIT-Lizenz](LICENSE).

Verwendete Bibliotheken haben eigene Lizenzen. Wichtig für die fertige EXE: [PySide6-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets) steht unter der GPLv3, deshalb gelten für die gebündelte Programmdatei auch deren Bedingungen. PySide6/Qt steht unter der LGPLv3, Saxon-HE unter der MPL 2.0, das Raketen-Symbol stammt aus [Lucide](https://lucide.dev) (ISC). Die PDF-Schrift [Inter](https://rsms.me/inter/) steht unter der SIL Open Font License 1.1 (`src/resources/fonts/LICENSE.txt`).
