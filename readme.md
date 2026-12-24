# SokoIur Kanzlei

Zentrale Kanzleilösung auf Basis von Python / Tkinter mit gemeinsamem Kern (`si_core`), PostgreSQL-Datenhaltung (inkl. lokalem Offline-PostgreSQL-Spiegel für Notebooks) sowie direkter Anbindung an **SokoIur eRechnung** (`SokoIur_eRechnung.exe`).

- **Website:** [https://6078.de](https://6078.de)
- **Updatepaket (SokoIur Kanzlei):** `https://6078.de/sokoiur_akte_update.exe`
- **SokoIur eRechnung (Hauptseite):** [https://erech.6078.de](https://erech.6078.de)
- **SokoIur eRechnung (GitHub):** [https://github.com/JSoko/SokoIur-eRechnung-Zugferd](https://github.com/JSoko/SokoIur-eRechnung-Zugferd)

## Funktionsumfang

* **Aktenverwaltung (`aktes.exe`):** Aktenbaum (`tree_akte`), Bereiche `Dokumente`, `Cloud` und `Bea`, Hover-Vorschauen, Papierkorb sowie Beteiligten- und Rollenpflege (`Adresse.exe`)
* **Fristen & Wiedervorlagen (`Fristen.exe`):** PostgreSQL-gestützte Fristenverwaltung inkl. Arbeitsmodus „Erledigung“, Fokus-Timer, Statistik und Posteingang (`P` / `Strg+P`)
* **Notizenverwaltung (`--notizen`):** Aktenbezogene und aktenlose Markdown-Notizen, `wv:DDMMYY`-Wiedervorlagen und PostgreSQL-Volltextsuche über den GIN-Index `idx_notizen_suchindex_fts_gin`
* **Dokumentenerstellung & E-Mail-Übergabe:** RTF- und DOCX-Vorlagenengine (`{{Cursor}}`, Platzhalter) sowie Übergabe an E-Mailprogramme (u. a. Thunderbird-Anbindung)
* **Akteneinsichtsportal (`AEPortal.exe`):** Automatisierter Abruf und Download elektronischer Akteneinsichten
* **Buchhaltung & RVG:** Spesen, Aktenbuchhaltung (`aktenbh.exe`), Finanzbuchhaltung (`fibu.exe`), E/A-Auswertung (`FibuEA.exe`), Zins-/Forderungsrechner und RVG-Abrechnung (`rvg.exe`)
* **eInvoice / SokoIur eRechnung:** Übergabe von RVG-Rechnungen an `SokoIur_eRechnung.exe` (ZUGFeRD & XRechnung nach EN 16931); Nummernreservierung und Buchung in `public.aktenkonto` erfolgen erst nach bestätigter Erstellung
* **Nextcloud-Abgleich (`NcSiSync.exe`):** CardDAV-Synchronisation des Adressbestands auf PostgreSQL-Basis (GUI, CLI und Dienstbetrieb)
* **Offlinebetrieb:** Lokaler PostgreSQL-Spiegel (`127.0.0.1:5432`) für Notebooks inkl. Sync-Workflow über `si_konfig.exe` / `aktes.exe` (SQLite-Spiegel sind entfernt; `*.mdb`-Abgleich nur manuell in Ausnahmefällen)

## Architektur & Verzeichnisstruktur

```text
si/
├── si_core/          # Gemeinsamer Kern (Konfiguration, Repositories, Offline-Store, Vorlagen, RVG, Zins)
├── web/              # Website für 6078.de (index.html, hilfe.html, impressum.html, datenschutz.html, style.css)
└── ...               # Weitere Arbeits- und Hilfsskripte (u. a. SokoIur_Akte_Hilfe.html)
```

* **Konfiguration & Status:** Arbeitsplatzbezogen in `%APPDATA%\SokoIur\lokal.siu`, kanzleiweit in `netz.siu` sowie Verbindungsstatus in `%APPDATA%\SokoIur\systemstatus.json`.
* **Eigenständigkeit von eRech:** `SokoIur_eRechnung.exe` bleibt eigenständig lauffähig und besitzt einen eigenen Installer.

## Systemvoraussetzungen

* **Arbeitsplatz:** Windows 11 Arbeitsplatz (Zielpfad für Kanzlei-Installation: `C:\Program Files\si_akte\`)
* **Datenbank:** PostgreSQL-Server (Port `5432`, z. B. `sokoiur_adressen`), optional lokale PostgreSQL-Instanz für den Offlinebetrieb auf Notebooks
* **Konfiguration:** Zentrale Einrichtung über `si_konfig.exe`

## Installation & Update

1. Updatepaket `sokoiur_akte_update.exe` von `https://6078.de/sokoiur_akte_update.exe` herunterladen.
2. Bei Windows SmartScreen (*„Der Computer wurde durch Windows geschützt“*): **Weitere Informationen** → **Trotzdem ausführen** wählen.
3. PostgreSQL-Verbindung, `lokal.siu` / `netz.siu` und `systemstatus.json` über `si_konfig.exe` prüfen.

## Dokumentation

Das ausführliche Handbuch liegt in `SokoIur_Akte_Hilfe.html` (und auf `6078.de` unter `hilfe.html` inline eingebettet).

## Anbieter, Lizenz & Rechtliches

* **Anbieter / Distribution:** Ursula Sokolowski EDV, Offenbacher Str. 99, 63263 Neu-Isenburg (`SokoIur@6078.de`)
* **B2B-Hinweise & AGB:** [https://erech.6078.de/agb.html](https://erech.6078.de/agb.html)
* **Haftungsausschluss:** Die Nutzung erfolgt auf eigene Verantwortung; eine Gewährleistung für inhaltliche, technische, steuerliche oder behördliche Anerkennung wird ausgeschlossen.