# Trader Skill

Ein Skill für [Claude Code](https://claude.com/claude-code), der ein Team von KI-Trading-Agenten **mit Spielgeld** gegen echte Krypto-Kurse handeln lässt.

- **Du wählst das Startkapital** (z. B. 100 €). Jeder Agent setzt höchstens 2 € pro Trade ein.
- **Kein Raten:** Vor jedem Kauf liest der Agent die aktuellen News und wertet den Chart aus (Trend, RSI, MACD, ATR, Unterstützungen und Widerstände, Volumen). Ohne frische Analyse lehnt das Programm den Kauf ab.
- **Auslese:** Wer Verlust macht, wird gefeuert und ersetzt. Wer Gewinn macht, klont sich.
- **Du behältst die Kontrolle:** Bei jedem Gewinn bekommst du eine Push-Nachricht aufs Handy mit **Weiter** und **Stopp**.
- **Sieht aus wie eine App:** Ein Cockpit neben dem Chat zeigt Kapitalkurve, Agenten, Positionen und das Journal mit allen Begründungen.

> **Nur Spielgeld.** Der Skill führt keine echten Trades aus, verbindet sich mit keinem Broker und gibt keine Anlageberatung. Die Kurse sind echt, das Geld nicht.

## Installation

Voraussetzungen: Claude Code, Python 3.9 oder neuer (auf dem Mac vorhanden), Internet.

```bash
git clone https://github.com/paulhng333/trader-skill.git ~/.claude/skills/trader-skill
```

Danach in Claude Code:

```text
/trader-skill
```

Für Nachrichten aufs Handy: App **ntfy** installieren (kostenlos, iPhone und Android) und den Kanal abonnieren, den der Skill beim Start anzeigt.

## Bedienung

| Du tippst | Es passiert |
|---|---|
| `/trader-skill` | Start beim ersten Mal, danach eine Runde |
| `status` | Übersicht |
| `weiter` / `stopp` | Antwort nach einem Gewinn (geht auch per Knopf auf dem Handy oder im Cockpit) |
| `cockpit` | Cockpit öffnen |

Dauerbetrieb, alle 30 Minuten eine Runde:

```text
/loop 30m /trader-skill runde
```

Das läuft, solange Claude Code offen und der Mac wach ist.

## So funktioniert es

**Agenten-Stile.** Jeder Agent hat einen Stil und einen Coin:

| Stil | Kauft, wenn … |
|---|---|
| Trendfolger | im Aufwärtstrend ein Rücksetzer kommt (Kurs über SMA 50, RSI 40–55) |
| Ausbrecher | das 24-h-Hoch mit hohem Volumen überwunden wird |
| Gegenläufer | der Kurs überverkauft an einer Unterstützung liegt (RSI unter 30) und die News nicht negativ sind |
| Nachrichten-Trader | eine klar positive, frische Meldung kommt und der Chart sie bestätigt |

Ein Klon übernimmt Stil und Coin des Gewinners, ein neu eingestellter Agent bekommt einen anderen Stil. So setzt sich durch, was funktioniert.

**Ein Trade.** Stop-Loss und Kursziel setzt der Agent aus dem Chart, das Ziel muss mindestens 1,5 × so weit entfernt sein wie der Stop. Gebühren (Standard 0,5 % pro Kauf und Verkauf, einstellbar, auch fest in €) werden abgezogen. Beim Prüfen werden alle 5-Minuten-Kerzen seit dem Kauf angeschaut. Liegen Stop und Ziel in derselben Kerze, zählt der Stop. Nach 48 h wird verkauft. Erfolg heißt Gewinn nach Gebühren.

**Realistisch bleiben.** Mit 2 € Einsatz bringt ein Treffer meist wenige Cent. Das ist gewollt: Es geht darum zu sehen, ob die Agenten über viele Trades besser abschneiden als Zufall – nicht um schnelles Geld.

## Daten und Datenschutz

- Alles liegt lokal in `~/trader-skill/` (`zustand.json`, `journal.md`, `cockpit.html`). Anderer Ort: Umgebungsvariable `TRADER_SKILL_HOME`.
- Kurse: öffentliche Kraken-API, nur lesend, ohne Konto.
- News: RSS-Feeds von CoinDesk und Cointelegraph, dazu die Websuche von Claude.
- Push: [ntfy.sh](https://ntfy.sh) über einen zufällig erzeugten Kanalnamen. Gesendet werden nur Spielgeld-Zahlen.

## Entwickeln

```bash
python3 -m unittest discover -s tests
```

`sim.py` enthält die Spiel-Logik und die Befehle, `netz.py` Kurse, News und Push, `cockpit.html` die Vorlage fürs Cockpit, `SKILL.md` die Anleitung für Claude.

## Lizenz

MIT – siehe [LICENSE](LICENSE).
