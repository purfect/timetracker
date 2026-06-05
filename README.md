# TimeTracker

Ein einfacher, lokaler Zeittracker mit grafischer Oberfläche (Tkinter) und SQLite-Backend.

Der Fokus liegt auf schneller Zeiterfassung, sauberer Kontierung und Wochen-/Tagesauswertungen ohne Cloud-Abhängigkeiten.

## Features

- Start/Stop-Zeiterfassung mit Live-Status
- Pause/Fortsetzen bei laufenden Einträgen
- Automatische Kontierung auf 15-Minuten-Blöcke
- Themen und Kontierungen anlegen, bearbeiten, aktiv/deaktivieren
- Manuelle Buchung über
  - Start/Ende oder
  - reine Minutenangabe
- Einträge bearbeiten und löschen
- Zeitraumansicht mit Eintragsliste
- Report nach Thema inkl. Tages-Summen
- Wochenansicht inkl. Zusammenfassung nach Kontierung
- Suchfunktion über Notiz, Thema und Kontierung
- Erinnerungen
  - einmalig oder wöchentlich wiederkehrend
  - Snooze (5/10/30 Minuten)
- CSV-Export für ausgewählten Zeitraum
- Datenbank-Backup über die UI
- Automatische SQLite-Schema-Migration beim Start

## Tech Stack

- Python 3
- Tkinter (GUI)
- SQLite3 (lokale Datei-Datenbank)

## Projektstruktur

- `timetracker.py` - Anwendungscode (GUI, Logik, Datenzugriff)
- `timetracker.sqlite3` - lokale Datenbank

## Voraussetzungen

- Python 3.10+ empfohlen
- Tkinter-Unterstützung in der Python-Installation
- Windows, macOS oder Linux mit Desktop-Umgebung

## Start

```bash
python timetracker.py
```

Beim ersten Start wird die SQLite-Datenbank automatisch initialisiert bzw. migriert.

## Bedienung (Kurzüberblick)

1. Kontierung anlegen
2. Thema anlegen und einer Kontierung zuordnen
3. Thema auswählen und mit Start beginnen
4. Bei Bedarf pausieren/fortsetzen
5. Mit Stop beenden (Dauer + kontierte Minuten werden gespeichert)
6. Reports/Wochenansicht prüfen oder CSV exportieren

## Abrechnungslogik

- Tatsächliche Dauer wird in Minuten berechnet.
- Kontierte Dauer wird auf den nächsten 15-Minuten-Block aufgerundet.
- Mindestblock: 15 Minuten.
- Bei Pausen zählt nur die aktive Arbeitszeit für die Kontierung.

## Daten & Sicherheit

- Alle Daten bleiben lokal in `timetracker.sqlite3`.
- Regelmäßiges Backup wird empfohlen (Menü: Datei -> Backup erstellen).


