#!/usr/bin/env python3
"""Trader Skill – Trading-Agenten mit Spielgeld.

Alle Trades sind simuliert. Dieses Programm führt niemals echte Orders aus,
kennt keine Broker-Zugangsdaten und gibt keine Anlageempfehlungen.

Aufruf: python3 sim.py <befehl> [optionen]   (python3 sim.py -h zeigt alle Befehle)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import secrets
import sys
import time
from pathlib import Path

import netz

HIER = Path(__file__).resolve().parent

STILE = {
    "trendfolger": {
        "name": "Trendfolger",
        "regel": "Kauft Rücksetzer im Aufwärtstrend: Kurs über SMA 50, SMA 20 über SMA 50, "
                 "RSI zwischen 40 und 55. Stop unter dem letzten Tief oder 1,5 × ATR, "
                 "Ziel am nächsten Widerstand (Hoch 24 h / 7 Tage).",
    },
    "ausbrecher": {
        "name": "Ausbrecher",
        "regel": "Kauft, wenn der Kurs das 24-h-Hoch überwindet und das Volumen mindestens "
                 "1,5 × über dem Durchschnitt liegt. Stop knapp unter dem alten Hoch, "
                 "Ziel mindestens 1,5 × Stop-Abstand.",
    },
    "gegenlaeufer": {
        "name": "Gegenläufer",
        "regel": "Kauft überverkaufte Kurse (RSI unter 30) nahe einer Unterstützung "
                 "(Tief 24 h / 7 Tage) – nur wenn die News nicht negativ sind. "
                 "Stop unter der Unterstützung, Ziel an der SMA 20.",
    },
    "nachrichten": {
        "name": "Nachrichten-Trader",
        "regel": "Kauft nur bei einer klar positiven, frischen Meldung (jünger als 12 h) "
                 "zum Coin, wenn der Chart sie bestätigt (Kurs steigt, MACD über Signal). "
                 "Stop 1,5 × ATR, Ziel mindestens 1,5 × Stop-Abstand.",
    },
}

COIN_WOERTER = {
    "BTC": ["bitcoin", "btc"],
    "ETH": ["ethereum", "ether", "eth"],
    "SOL": ["solana", "sol"],
    "XRP": ["xrp", "ripple"],
    "ADA": ["cardano", "ada"],
    "DOGE": ["dogecoin", "doge"],
    "DOT": ["polkadot", "dot"],
    "LINK": ["chainlink", "link"],
    "AVAX": ["avalanche", "avax"],
    "LTC": ["litecoin", "ltc"],
}

STATUS_TEXT = {
    "laeuft": "● läuft",
    "wartet": "◐ wartet auf dich (weiter / stopp)",
    "gestoppt": "■ gestoppt",
    "spielende": "■ Spielende – Kapital aufgebraucht",
}
ENDE = ("gestoppt", "spielende")
ANALYSE_GUELTIG_S = 3600
JOURNAL_MAX = 500
VERLAUF_MAX = 2000


class Fehler(Exception):
    """Eine Regel des Spiels verhindert die Aktion. Die Meldung ist für Menschen."""


class KeinSpiel(Fehler):
    pass


# ───────────────────────────── Formatierung ─────────────────────────────

def zahl(x: float, stellen: int = 2) -> str:
    s = f"{x:,.{stellen}f}"
    return s.replace(",", "§").replace(".", ",").replace("§", ".")


def eur(x: float, stellen: int = 2, vorzeichen: bool = False) -> str:
    if vorzeichen:
        return ("+" if x >= 0 else "−") + zahl(abs(x), stellen) + " €"
    return zahl(x, stellen) + " €"


def kurs_fmt(x: float) -> str:
    return eur(x, 2 if x >= 1 else 6)


def zeit_fmt(ts: float) -> str:
    return time.strftime("%d.%m. %H:%M", time.localtime(ts))


# ───────────────────────────── Konto und Agenten ─────────────────────────────

def neues_konto(kapital, einsatz, coins, gebuehr_prozent, gebuehr_fix, jetzt, rng,
                kanal=None, server="https://ntfy.sh") -> dict:
    coins = [c.strip().upper() for c in coins if c.strip()]
    if kapital <= 0:
        raise Fehler("Das Startkapital muss größer als 0 sein.")
    if einsatz <= 0 or einsatz > kapital:
        raise Fehler("Der Einsatz muss größer als 0 und höchstens so groß wie das Startkapital sein.")
    if gebuehr_fix >= einsatz:
        raise Fehler("Die feste Gebühr ist so hoch wie der Einsatz – damit kann kein Agent etwas kaufen.")
    if not 0 <= gebuehr_prozent < 50:
        raise Fehler("Die prozentuale Gebühr muss zwischen 0 und 50 liegen.")
    if not coins:
        raise Fehler("Mindestens ein Coin wird gebraucht.")
    z = {
        "version": 1,
        "erstellt": jetzt,
        "einstellungen": {
            "startkapital": float(kapital),
            "einsatz": float(einsatz),
            "coins": coins,
            "gebuehr_prozent": float(gebuehr_prozent),
            "gebuehr_fix": float(gebuehr_fix),
            "max_haltedauer_h": 48,
            "min_chance_risiko": 1.5,
            "ntfy_server": server,
            "ntfy_kanal": kanal,
        },
        "kapital_frei": float(kapital),
        "status": "laeuft",
        "runde": 0,
        "naechste_nr": 1,
        "naechste_pos": 1,
        "agenten": [],
        "positionen": [],
        "abgeschlossen": [],
        "verlauf": [{"zeit": jetzt, "kapital": float(kapital)}],
        "journal": [],
        "analysen": {},
        "letzte_kurse": {},
        "ausstehende_klone": [],
        "offene_antwort": None,
    }
    _journal(z, jetzt, None, "start", f"Neues Spiel mit {eur(kapital)} Spielgeld, "
                                        f"Einsatz {eur(einsatz)} pro Trade.")
    _einstellen(z, rng, jetzt)
    return z


def agent(z: dict, agent_id: str) -> dict:
    for a in z["agenten"]:
        if a["id"].upper() == str(agent_id).upper():
            return a
    raise Fehler(f"Agent {agent_id} gibt es nicht.")


def agent_name(a: dict) -> str:
    return f"Agent {a['nr']} ({STILE[a['stil']]['name']}, {a['coin']})"


def freie_plaetze(z: dict) -> int:
    einsatz = z["einstellungen"]["einsatz"]
    mit_position = {p["agent"] for p in z["positionen"]}
    leer = sum(1 for a in z["agenten"] if a["status"] == "aktiv" and a["id"] not in mit_position)
    return int((z["kapital_frei"] + 1e-9) // einsatz) - leer


def _einstellen(z, rng, jetzt, eltern=None, ausser_stil=None, ausser_coin=None) -> dict:
    nr = z["naechste_nr"]
    z["naechste_nr"] += 1
    if eltern:
        stil, coin, generation = eltern["stil"], eltern["coin"], eltern["generation"] + 1
    else:
        stile = sorted(s for s in STILE if s != ausser_stil) or sorted(STILE)
        coins = [c for c in z["einstellungen"]["coins"] if c != ausser_coin] or z["einstellungen"]["coins"]
        stil, coin, generation = rng.choice(stile), rng.choice(coins), 1
    a = {
        "id": f"A{nr}", "nr": nr, "stil": stil, "coin": coin,
        "status": "aktiv" if freie_plaetze(z) >= 1 else "wartet_auf_kapital",
        "eltern": eltern["id"] if eltern else None, "generation": generation,
        "trades": 0, "gewinne": 0, "bilanz": 0.0, "abgewartet": 0,
        "eingestellt": jetzt, "gefeuert": None,
    }
    z["agenten"].append(a)
    if eltern:
        text = f"{agent_name(a)} ist ein Klon von Agent {eltern['nr']}."
    else:
        text = f"{agent_name(a)} wurde eingestellt."
    if a["status"] == "wartet_auf_kapital":
        text += " Wartet, bis Kapital frei wird."
    _journal(z, jetzt, a["id"], "klon" if eltern else "eingestellt", text)
    return a


def _befoerdern(z, jetzt):
    for a in z["agenten"]:
        if a["status"] == "wartet_auf_kapital" and freie_plaetze(z) >= 1:
            a["status"] = "aktiv"
            _journal(z, jetzt, a["id"], "aktiv", f"{agent_name(a)} hat jetzt Kapital und legt los.")


def _journal(z, jetzt, agent_id, art, text, **extra):
    eintrag = {"zeit": jetzt, "agent": agent_id, "art": art, "text": text}
    eintrag.update({k: v for k, v in extra.items() if v})
    z["journal"].append(eintrag)
    del z["journal"][:-JOURNAL_MAX]


def analyse_vermerken(z: dict, coin: str, art: str, jetzt: float) -> None:
    z["analysen"].setdefault(coin.upper(), {})[art] = jetzt


# ───────────────────────────── Handeln ─────────────────────────────

def _gebuehr(e: dict, betrag: float) -> float:
    return betrag * e["gebuehr_prozent"] / 100 + e["gebuehr_fix"]


def kaufen(z, agent_id, stop, ziel, begruendung, news, markt, jetzt) -> dict:
    e = z["einstellungen"]
    if z["status"] in ENDE:
        raise Fehler("Das Spiel ist beendet. Mit `start --neu` beginnt ein neues.")
    if z["status"] == "wartet":
        raise Fehler("Pause: Ein Gewinn wartet auf deine Antwort (weiter / stopp). Bis dahin wird nicht gekauft.")
    a = agent(z, agent_id)
    if a["status"] != "aktiv":
        raise Fehler(f"{agent_name(a)} ist nicht aktiv ({a['status']}).")
    if any(p["agent"] == a["id"] for p in z["positionen"]):
        raise Fehler(f"{agent_name(a)} hat schon eine offene Position.")
    if not (begruendung or "").strip() or not (news or "").strip():
        raise Fehler("Ohne Begründung aus Chart und News wird nicht gekauft.")
    coin = a["coin"]
    analysen = z["analysen"].get(coin, {})
    for art, befehl in (("chart", "chart"), ("news", "news")):
        t = analysen.get(art)
        if t is None or jetzt - t > ANALYSE_GUELTIG_S:
            raise Fehler(f"Für {coin} fehlt eine frische Analyse: zuerst `{befehl} {coin}` ausführen "
                         f"(höchstens 60 Minuten alt). Nicht gambeln.")
    if z["kapital_frei"] < e["einsatz"] - 1e-9:
        raise Fehler(f"Nicht genug freies Kapital ({eur(z['kapital_frei'])}) für einen Einsatz von {eur(e['einsatz'])}.")
    ticker = markt.ticker([coin])[coin]
    preis = ticker["ask"]
    stop, ziel = float(stop), float(ziel)
    if not stop < preis < ziel:
        raise Fehler(f"Stop ({kurs_fmt(stop)}) muss unter und Ziel ({kurs_fmt(ziel)}) über dem "
                     f"Kaufkurs ({kurs_fmt(preis)}) liegen.")
    chance, risiko = ziel - preis, preis - stop
    if chance < e["min_chance_risiko"] * risiko - 1e-12:
        raise Fehler(f"Chance/Risiko nur {chance / risiko:.2f} – verlangt sind mindestens "
                     f"{zahl(e['min_chance_risiko'], 1)}. Ziel höher oder Stop enger setzen, oder abwarten.")
    gebuehr = _gebuehr(e, e["einsatz"])
    menge = (e["einsatz"] - gebuehr) / preis
    pos = {
        "id": f"P{z['naechste_pos']}", "agent": a["id"], "coin": coin, "menge": menge,
        "einstieg": preis, "einsatz": e["einsatz"], "gebuehr_kauf": gebuehr,
        "stop": stop, "ziel": ziel, "zeit": jetzt,
        "begruendung": begruendung.strip(), "news": news.strip(),
    }
    z["naechste_pos"] += 1
    z["kapital_frei"] -= e["einsatz"]
    z["positionen"].append(pos)
    z["letzte_kurse"][coin] = ticker["bid"]
    _journal(z, jetzt, a["id"], "kauf",
             f"{agent_name(a)} kauft für {eur(e['einsatz'])} zu {kurs_fmt(preis)} · "
             f"Stop {kurs_fmt(stop)} · Ziel {kurs_fmt(ziel)}",
             begruendung=pos["begruendung"], news=pos["news"])
    return pos


def abwarten(z, agent_id, begruendung, jetzt) -> None:
    a = agent(z, agent_id)
    if a["status"] == "gefeuert":
        raise Fehler(f"{agent_name(a)} ist gefeuert.")
    if not (begruendung or "").strip():
        raise Fehler("Bitte kurz begründen, warum der Agent abwartet.")
    a["abgewartet"] += 1
    _journal(z, jetzt, a["id"], "abwarten", f"{agent_name(a)} wartet ab.", begruendung=begruendung.strip())


def _ausstieg_finden(pos, kerzen):
    for k in kerzen:
        t, o, h, l = float(k[0]), float(k[1]), float(k[2]), float(k[3])
        if t < pos["zeit"]:
            continue
        if l <= pos["stop"]:  # Stop zählt zuerst – vorsichtig gerechnet
            return "stop", min(o, pos["stop"]), t
        if h >= pos["ziel"]:
            return "ziel", max(o, pos["ziel"]), t
    return None


def _schliessen(z, pos, kurs, grund, zeit) -> dict:
    e = z["einstellungen"]
    erloes = pos["menge"] * kurs
    gebuehr = min(_gebuehr(e, erloes), erloes)
    ergebnis = erloes - gebuehr - pos["einsatz"]
    z["kapital_frei"] += erloes - gebuehr
    z["positionen"].remove(pos)
    ab = dict(pos, ausstieg=kurs, ausstieg_zeit=zeit, grund=grund, gebuehr_verkauf=gebuehr, ergebnis=ergebnis)
    z["abgeschlossen"].append(ab)
    a = agent(z, pos["agent"])
    a["trades"] += 1
    a["bilanz"] += ergebnis
    grund_text = {"ziel": "Ziel erreicht", "stop": "Stop-Loss", "zeit": "48 h abgelaufen", "stopp": "Stopp"}[grund]
    _journal(z, zeit, a["id"], "verkauf",
             f"{agent_name(a)} verkauft zu {kurs_fmt(kurs)} ({grund_text}): {eur(ergebnis, vorzeichen=True)}")
    return ab


def gesamtwert(z: dict, kurse: dict | None = None) -> float:
    kurse = kurse or {}
    wert = z["kapital_frei"]
    for p in z["positionen"]:
        k = (kurse.get(p["coin"]) or {}).get("bid") or z["letzte_kurse"].get(p["coin"]) or p["einstieg"]
        wert += p["menge"] * k
    return wert


def _verlauf(z, kurse, jetzt):
    z["verlauf"].append({"zeit": jetzt, "kapital": round(gesamtwert(z, kurse), 6)})
    del z["verlauf"][:-VERLAUF_MAX]


def pruefen(z, markt, melder, jetzt, rng) -> list:
    if z["status"] in ENDE:
        return ["Das Spiel ist beendet. Mit `start --neu` beginnt ein neues."]
    e = z["einstellungen"]
    # Erst alle Marktdaten holen, dann verändern – fällt das Netz aus, bleibt alles wie es war.
    coins = sorted({p["coin"] for p in z["positionen"]})
    kurse = markt.ticker(coins) if coins else {}
    kerzen = {c: markt.kerzen(c, 5) for c in coins}

    z["runde"] += 1
    ereignisse, gefeuert = [], []
    for pos in list(z["positionen"]):
        a = agent(z, pos["agent"])
        frist = pos["zeit"] + e["max_haltedauer_h"] * 3600
        treffer = _ausstieg_finden(pos, [k for k in kerzen[pos["coin"]] if float(k[0]) < frist])
        if treffer:
            grund, kurs, t = treffer
        elif jetzt >= frist:
            grund, kurs, t = "zeit", kurse[pos["coin"]]["bid"], jetzt
        else:
            continue
        ab = _schliessen(z, pos, kurs, grund, t)
        if ab["ergebnis"] > 0:
            a["gewinne"] += 1
            z["ausstehende_klone"].append(a["id"])
            if z["status"] != "wartet":
                z["status"] = "wartet"
                z["offene_antwort"] = {"seit": jetzt}
            ereignisse.append(f"✓ {agent_name(a)}: Gewinn {eur(ab['ergebnis'], vorzeichen=True)} – "
                              f"wird geklont, Pause bis zu deiner Antwort.")
            melder.senden(
                f"Gewinn {eur(ab['ergebnis'], vorzeichen=True)} – weiter traden?",
                f"{agent_name(a)} hat Gewinn gemacht. Kapital jetzt {eur(gesamtwert(z, kurse))} "
                f"(Start {eur(e['startkapital'])}, Spielgeld).",
                knoepfe=True)
            _journal(z, jetzt, a["id"], "pause", "Gewinn gesichert – Pause bis zu deiner Antwort (weiter / stopp).")
        else:
            a["status"] = "gefeuert"
            a["gefeuert"] = t
            gefeuert.append(a)
            ereignisse.append(f"✗ {agent_name(a)}: {eur(ab['ergebnis'], vorzeichen=True)} – gefeuert.")
            _journal(z, jetzt, a["id"], "gefeuert", f"{agent_name(a)} wurde gefeuert.")

    for c in kurse:
        z["letzte_kurse"][c] = kurse[c]["bid"]

    if not z["positionen"] and z["kapital_frei"] < e["einsatz"] - 1e-9:
        z["status"] = "spielende"
        z["ausstehende_klone"] = []
        z["offene_antwort"] = None
        ereignisse.append("■ Spielende: Das Kapital reicht nicht mehr für einen Trade.")
        _journal(z, jetzt, None, "spielende", f"Spielende mit {eur(z['kapital_frei'])}.")
        melder.senden("Trader: Spielende",
                      f"Das Kapital ({eur(z['kapital_frei'])}) reicht nicht mehr für einen Trade. "
                      f"Start war {eur(e['startkapital'])} (Spielgeld).", knoepfe=False)
    else:
        _befoerdern(z, jetzt)
        for alt in gefeuert:
            neu = _einstellen(z, rng, jetzt, ausser_stil=alt["stil"], ausser_coin=alt["coin"])
            ereignisse.append(f"+ {agent_name(neu)} übernimmt.")
    _verlauf(z, kurse, jetzt)
    return ereignisse


def stoppen(z, markt, melder, jetzt) -> list:
    if z["status"] in ENDE:
        raise Fehler("Das Spiel ist schon beendet.")
    e = z["einstellungen"]
    coins = sorted({p["coin"] for p in z["positionen"]})
    kurse = markt.ticker(coins) if coins else {}
    ereignisse = []
    for pos in list(z["positionen"]):
        ab = _schliessen(z, pos, kurse[pos["coin"]]["bid"], "stopp", jetzt)
        ereignisse.append(f"Position {pos['coin']} von Agent {agent(z, pos['agent'])['nr']} geschlossen: "
                          f"{eur(ab['ergebnis'], vorzeichen=True)}")
    z["status"] = "gestoppt"
    z["ausstehende_klone"] = []
    z["offene_antwort"] = None
    _verlauf(z, kurse, jetzt)
    diff = z["kapital_frei"] - e["startkapital"]
    text = f"Endkapital {eur(z['kapital_frei'])} (Start {eur(e['startkapital'])}, {eur(diff, vorzeichen=True)}). Spielgeld."
    _journal(z, jetzt, None, "stopp", "Gestoppt. " + text)
    melder.senden("Trader gestoppt", text, knoepfe=False)
    ereignisse.append("■ Gestoppt. " + text)
    return ereignisse


def antwort_anwenden(z, antwort, markt, melder, jetzt, rng) -> list:
    antwort = (antwort or "").strip().lower()
    if antwort == "stopp":
        return stoppen(z, markt, melder, jetzt)
    if antwort != "weiter":
        raise Fehler("Die Antwort muss „weiter“ oder „stopp“ sein.")
    if z["status"] != "wartet":
        raise Fehler("Gerade wartet kein Gewinn auf deine Antwort.")
    ereignisse = []
    for aid in z["ausstehende_klone"]:
        klon = _einstellen(z, rng, jetzt, eltern=agent(z, aid))
        zusatz = " (wartet auf Kapital)" if klon["status"] == "wartet_auf_kapital" else ""
        ereignisse.append(f"+ {agent_name(klon)} – Klon von Agent {agent(z, aid)['nr']}{zusatz}.")
    z["ausstehende_klone"] = []
    z["status"] = "laeuft"
    z["offene_antwort"] = None
    _journal(z, jetzt, None, "weiter", "Weiter – das Team handelt wieder.")
    ereignisse.append("● Weiter geht's.")
    return ereignisse


# ───────────────────────────── Chart und News ─────────────────────────────

def _sma(werte, n):
    return sum(werte[-n:]) / n if len(werte) >= n else None


def _ema_reihe(werte, n):
    if len(werte) < n:
        return []
    k = 2 / (n + 1)
    ema = sum(werte[:n]) / n
    reihe = [ema]
    for w in werte[n:]:
        ema = w * k + ema * (1 - k)
        reihe.append(ema)
    return reihe


def _rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    gewinne = [max(b - a, 0) for a, b in zip(closes, closes[1:])]
    verluste = [max(a - b, 0) for a, b in zip(closes, closes[1:])]
    ag, av = sum(gewinne[:n]) / n, sum(verluste[:n]) / n
    for g, v in zip(gewinne[n:], verluste[n:]):
        ag, av = (ag * (n - 1) + g) / n, (av * (n - 1) + v) / n
    if ag == 0 and av == 0:
        return 50.0
    if av == 0:
        return 100.0
    return 100 - 100 / (1 + ag / av)


def _atr(hochs, tiefs, closes, n=14):
    if len(closes) < n + 1:
        return None
    trs = [max(hochs[i] - tiefs[i], abs(hochs[i] - closes[i - 1]), abs(tiefs[i] - closes[i - 1]))
           for i in range(1, len(closes))]
    atr = sum(trs[:n]) / n
    for tr in trs[n:]:
        atr = (atr * (n - 1) + tr) / n
    return atr


def kennzahlen(kerzen: list) -> dict:
    """Kennzahlen aus Stundenkerzen [zeit, open, high, low, close, vwap, volumen, anzahl]."""
    closes = [float(k[4]) for k in kerzen]
    hochs = [float(k[2]) for k in kerzen]
    tiefs = [float(k[3]) for k in kerzen]
    vols = [float(k[6]) for k in kerzen]
    sma20, sma50 = _sma(closes, 20), _sma(closes, 50)
    ema12, ema26 = _ema_reihe(closes, 12), _ema_reihe(closes, 26)
    macd = macd_signal = None
    if ema26:
        macd_reihe = [ema12[i + 14] - ema26[i] for i in range(len(ema26))]
        signal = _ema_reihe(macd_reihe, 9)
        if signal:
            macd, macd_signal = macd_reihe[-1], signal[-1]
    volumen_faktor = None
    if len(vols) >= 26:
        schnitt = sum(vols[-26:-2]) / 24
        volumen_faktor = vols[-2] / schnitt if schnitt > 0 else None
    kurs = closes[-1] if closes else None
    trend = "unklar"
    if sma20 is not None and sma50 is not None:
        if kurs > sma50 and sma20 > sma50:
            trend = "aufwärts"
        elif kurs < sma50 and sma20 < sma50:
            trend = "abwärts"
        else:
            trend = "seitwärts"
    return {
        "kurs": kurs,
        "aenderung_24h": (closes[-1] / closes[-25] - 1) * 100 if len(closes) >= 25 else None,
        "sma20": sma20, "sma50": sma50, "trend": trend,
        "rsi": _rsi(closes), "macd": macd, "macd_signal": macd_signal,
        "atr": _atr(hochs, tiefs, closes),
        "hoch_24h": max(hochs[-24:]) if hochs else None, "tief_24h": min(tiefs[-24:]) if tiefs else None,
        "hoch_7d": max(hochs[-168:]) if hochs else None, "tief_7d": min(tiefs[-168:]) if tiefs else None,
        "volumen_faktor": volumen_faktor,
        "anzahl": len(kerzen), "zeit": float(kerzen[-1][0]) if kerzen else None,
    }


def _passt(text, coin):
    woerter = COIN_WOERTER.get(coin.upper(), [coin.lower()])
    text = text.lower()
    return any(re.search(r"\b" + re.escape(w) + r"\b", text) for w in woerter)


def news_filtern(items, coin, jetzt, stunden=24):
    frisch = [i for i in items if i.get("zeit") and jetzt - i["zeit"] <= stunden * 3600]
    frisch.sort(key=lambda i: i["zeit"], reverse=True)
    zum_coin = [i for i in frisch if _passt(i["titel"] + " " + i.get("text", ""), coin)]
    markt = [i for i in frisch if i not in zum_coin]
    return zum_coin, markt


# ───────────────────────────── Speichern ─────────────────────────────

def laden(pfad) -> dict:
    try:
        with open(pfad, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise KeinSpiel("Es läuft noch kein Spiel. Zuerst `start` ausführen.")
    except json.JSONDecodeError:
        raise Fehler(f"{pfad} ist beschädigt. Mit `start --neu` beginnt ein neues Spiel.")


def speichern(z: dict, pfad) -> None:
    pfad = Path(pfad)
    tmp = pfad.with_name(pfad.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(z, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, pfad)


def journal_markdown(z: dict) -> str:
    zeilen = ["# Trader Skill – Journal", "", "Alle Trades mit Spielgeld.", ""]
    for j in reversed(z["journal"]):
        zeilen.append(f"## {zeit_fmt(j['zeit'])} · {j['text']}")
        if j.get("begruendung"):
            zeilen.append(f"- **Chart/Begründung:** {j['begruendung']}")
        if j.get("news"):
            zeilen.append(f"- **News:** {j['news']}")
        zeilen.append("")
    return "\n".join(zeilen)


def cockpit_daten(z: dict) -> dict:
    return {
        "einstellungen": z["einstellungen"],
        "status": z["status"], "runde": z["runde"],
        "kapital_frei": z["kapital_frei"], "gesamt": gesamtwert(z),
        "agenten": z["agenten"], "positionen": z["positionen"],
        "abgeschlossen": z["abgeschlossen"][-50:], "journal": z["journal"][-80:],
        "verlauf": z["verlauf"], "letzte_kurse": z["letzte_kurse"],
        "offene_antwort": z["offene_antwort"], "ausstehende_klone": z["ausstehende_klone"],
        "stile": {k: v["name"] for k, v in STILE.items()},
        "aktualisiert": time.time(),
    }


def cockpit_html(z: dict) -> str:
    vorlage = (HIER / "cockpit.html").read_text(encoding="utf-8")
    daten = json.dumps(cockpit_daten(z), ensure_ascii=False)
    daten = daten.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return vorlage.replace("/*__DATEN__*/null", daten)


# ───────────────────────────── Bildschirme (Chat im App-Stil) ─────────────────────────────

LINIE = "━" * 46


def bildschirm_status(z: dict) -> str:
    e = z["einstellungen"]
    gesamt = gesamtwert(z)
    mit_pos = {p["agent"]: p for p in z["positionen"]}
    zeilen = [LINIE, f" TRADER · Spielgeld{('Runde ' + str(z['runde'])).rjust(27)}", LINIE,
              f" Kapital   {eur(gesamt):>14}   ({eur(gesamt - e['startkapital'], vorzeichen=True)} seit Start)",
              f" Frei      {eur(z['kapital_frei']):>14}",
              f" Status    {STATUS_TEXT[z['status']]}", "", " AGENTEN"]
    for a in z["agenten"]:
        if a["status"] == "aktiv":
            zustand = "in Position" if a["id"] in mit_pos else "sucht Einstieg"
        else:
            zustand = {"gefeuert": "gefeuert", "wartet_auf_kapital": "wartet auf Kapital"}[a["status"]]
        herkunft = f" · Klon von A{agent(z, a['eltern'])['nr']}" if a["eltern"] else ""
        zeilen.append(f" {a['id']:<4} {STILE[a['stil']]['name']:<19} {a['coin']:<5} "
                      f"{zustand + herkunft:<28} {eur(a['bilanz'], vorzeichen=True)}")
    if z["positionen"]:
        zeilen += ["", " POSITIONEN"]
        for p in z["positionen"]:
            jetzt_kurs = z["letzte_kurse"].get(p["coin"])
            stand = f" · zuletzt {kurs_fmt(jetzt_kurs)}" if jetzt_kurs else ""
            zeilen.append(f" {p['agent']:<4} {p['coin']:<5} Kauf {kurs_fmt(p['einstieg'])} · "
                          f"Stop {kurs_fmt(p['stop'])} · Ziel {kurs_fmt(p['ziel'])}{stand}")
    zeilen += ["", " Befehle: runde · status · weiter · stopp · cockpit", LINIE]
    return "\n".join(zeilen)


def bildschirm_chart(coin: str, k: dict, z: dict | None) -> str:
    def f(x, stellen=2):
        return "–" if x is None else zahl(x, stellen)
    z_ = [f"CHART {coin}/EUR · Stundenkerzen ({k['anzahl']})",
          f"Kurs          {kurs_fmt(k['kurs'])}   24 h: {f(k['aenderung_24h'])} %",
          f"Trend         {k['trend']}   (SMA 20 {f(k['sma20'])} · SMA 50 {f(k['sma50'])})",
          f"RSI 14        {f(k['rsi'], 1)}",
          f"MACD          {f(k['macd'], 4)}   Signal {f(k['macd_signal'], 4)}",
          f"ATR 14        {f(k['atr'])}",
          f"24 h          Hoch {f(k['hoch_24h'])} · Tief {f(k['tief_24h'])}",
          f"7 Tage        Hoch {f(k['hoch_7d'])} · Tief {f(k['tief_7d'])}",
          f"Volumen       {f(k['volumen_faktor'])} × Durchschnitt (letzte volle Stunde)"]
    if z:
        for a in z["agenten"]:
            if a["coin"] == coin and a["status"] == "aktiv":
                z_.append(f"\nRegel für {agent_name(a)}:\n  {STILE[a['stil']]['regel']}")
    return "\n".join(z_)


def bildschirm_news(coin, zum_coin, markt, jetzt) -> str:
    def zeile(i):
        alter = (jetzt - i["zeit"]) / 3600
        wann = "vor <1 h" if alter < 1 else f"vor {alter:.0f} h"
        return f"  · {wann} · {i['quelle']}: {i['titel']}\n    {i['link']}"
    z_ = [f"NEWS {coin} – letzte 24 h ({len(zum_coin)})"]
    z_ += [zeile(i) for i in zum_coin[:15]] or ["  (keine Meldungen zu diesem Coin)"]
    z_ += ["", f"MARKT ALLGEMEIN ({min(len(markt), 10)} neueste)"]
    z_ += [zeile(i) for i in markt[:10]] or ["  (keine)"]
    return "\n".join(z_)


# ───────────────────────────── Kommandozeile ─────────────────────────────

class SichererMelder:
    """Ein Push-Fehler darf keine Runde abbrechen."""

    def __init__(self, innen):
        self.innen = innen
        self.warnungen = []

    def senden(self, titel, text, knoepfe=False):
        try:
            self.innen.senden(titel, text, knoepfe)
        except Exception as ex:  # noqa: BLE001
            self.warnungen.append(f"Push nicht gesendet: {ex}")


def datenordner() -> Path:
    return Path(os.environ.get("TRADER_SKILL_HOME", "~/trader-skill")).expanduser()


def _parser():
    p = argparse.ArgumentParser(prog="sim.py", description="Trader Skill – Trading-Agenten mit Spielgeld")
    u = p.add_subparsers(dest="befehl", required=True)
    s = u.add_parser("start", help="neues Spiel anlegen")
    s.add_argument("--kapital", type=float, default=100.0)
    s.add_argument("--einsatz", type=float, default=2.0)
    s.add_argument("--coins", default="BTC,ETH,SOL")
    s.add_argument("--gebuehr", type=float, default=0.5, help="Prozent pro Kauf und Verkauf")
    s.add_argument("--gebuehr-fix", type=float, default=0.0, help="feste € pro Kauf und Verkauf")
    s.add_argument("--neu", action="store_true", help="laufendes Spiel archivieren und neu beginnen")
    st = u.add_parser("status", help="Übersicht")
    st.add_argument("--json", action="store_true")
    c = u.add_parser("chart", help="Chart-Kennzahlen eines Coins")
    c.add_argument("coin")
    c.add_argument("--json", action="store_true")
    n = u.add_parser("news", help="Schlagzeilen eines Coins")
    n.add_argument("coin")
    n.add_argument("--stunden", type=float, default=24)
    k = u.add_parser("kaufen", help="Spielgeld-Kauf für einen Agenten")
    k.add_argument("agent")
    k.add_argument("--stop", type=float, required=True)
    k.add_argument("--ziel", type=float, required=True)
    k.add_argument("--begruendung", required=True, help="Chart-Begründung passend zum Stil")
    k.add_argument("--news", required=True, help="Stimmung + die 2–3 entscheidenden Meldungen")
    a = u.add_parser("abwarten", help="Entscheidung „kein Trade“ festhalten")
    a.add_argument("agent")
    a.add_argument("--begruendung", required=True)
    u.add_parser("pruefen", help="offene Positionen abrechnen, feuern/klonen")
    an = u.add_parser("antwort", help="Weiter/Stopp abfragen oder setzen")
    an.add_argument("wahl", nargs="?", choices=["weiter", "stopp"])
    u.add_parser("stopp", help="alles schließen und beenden")
    co = u.add_parser("cockpit", help="Cockpit-Seite neu schreiben und Pfad zeigen")
    co.add_argument("--server", action="store_true", help="Cockpit unter http://localhost:PORT bereitstellen")
    co.add_argument("--port", type=int, default=8765)
    u.add_parser("test-push", help="Testnachricht an die ntfy-App")
    return p


class _Sperre:
    def __init__(self, ordner: Path):
        self.pfad = ordner / ".sperre"

    def __enter__(self):
        import fcntl
        self.f = open(self.pfad, "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        import fcntl
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def _ablegen(z, ordner: Path):
    speichern(z, ordner / "zustand.json")
    (ordner / "journal.md").write_text(journal_markdown(z), encoding="utf-8")
    (ordner / "cockpit.html").write_text(cockpit_html(z), encoding="utf-8")


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    ordner = datenordner()
    ordner.mkdir(parents=True, exist_ok=True)
    if args.befehl == "cockpit" and args.server:
        return _cockpit_server(ordner, args.port)
    try:
        with _Sperre(ordner):
            return _ausfuehren(args, ordner, netz)
    except Fehler as ex:
        print(f"⚠ {ex}")
        return 1
    except netz.NetzFehler as ex:  # gespeichert wird erst nach Erfolg – nichts hat sich verändert
        print(f"⚠ {ex} Nichts wurde verändert – später nochmal versuchen.")
        return 2


def _cockpit_server(ordner: Path, port: int) -> int:
    """Stellt nur den Datenordner bereit, nur für diesen Rechner (127.0.0.1)."""
    import functools
    import http.server

    class Leise(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

    if not (ordner / "cockpit.html").exists():
        print("⚠ Noch kein Cockpit – zuerst `start` ausführen.")
        return 1
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Leise, directory=str(ordner)))
    print(f"Cockpit läuft: http://localhost:{port}/cockpit.html  (beenden mit Strg+C)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def _ausfuehren(args, ordner: Path, netz) -> int:
    pfad = ordner / "zustand.json"
    jetzt = time.time()
    rng = random.Random()
    b = args.befehl

    if b == "start":
        if pfad.exists() and not args.neu:
            raise Fehler("Es läuft schon ein Spiel. `status` zeigt es; `start --neu` archiviert es und beginnt neu.")
        coins = [c.strip().upper() for c in args.coins.split(",") if c.strip()]
        netz.KrakenMarkt().ticker(coins)  # prüft, ob es die Coins gibt
        kanal = "trader-" + secrets.token_hex(10)
        z = neues_konto(args.kapital, args.einsatz, coins, args.gebuehr, args.gebuehr_fix, jetzt, rng, kanal=kanal)
        if pfad.exists():
            archiv = ordner / f"zustand-{time.strftime('%Y%m%d-%H%M%S')}.json"
            os.replace(pfad, archiv)
            print(f"Altes Spiel archiviert: {archiv}")
        _ablegen(z, ordner)
        print(bildschirm_status(z))
        print(f"\nPush aufs Handy: App „ntfy“ installieren und den Kanal abonnieren:\n  {kanal}\n"
              f"(Server: {z['einstellungen']['ntfy_server']})")
        print(f"\nCockpit: file://{ordner / 'cockpit.html'}")
        return 0

    if b == "chart":
        coin = args.coin.upper()
        kerzen = netz.KrakenMarkt().kerzen(coin, 60)
        k = kennzahlen(kerzen)
        z = laden(pfad) if pfad.exists() else None
        if z:
            analyse_vermerken(z, coin, "chart", jetzt)
            _ablegen(z, ordner)
        print(json.dumps(k, indent=1) if args.json else bildschirm_chart(coin, k, z))
        return 0

    if b == "news":
        coin = args.coin.upper()
        items = netz.rss_holen()
        zum_coin, markt = news_filtern(items, coin, jetzt, args.stunden)
        z = laden(pfad) if pfad.exists() else None
        if z:
            analyse_vermerken(z, coin, "news", jetzt)
            _ablegen(z, ordner)
        print(bildschirm_news(coin, zum_coin, markt, jetzt))
        return 0

    z = laden(pfad)
    e = z["einstellungen"]
    melder = SichererMelder(netz.Ntfy(e["ntfy_server"], e["ntfy_kanal"]))

    if b == "status":
        print(json.dumps(cockpit_daten(z), indent=1, ensure_ascii=False) if args.json else bildschirm_status(z))
        return 0
    if b == "cockpit":
        _ablegen(z, ordner)
        print(f"file://{ordner / 'cockpit.html'}")
        return 0
    if b == "test-push":
        netz.Ntfy(e["ntfy_server"], e["ntfy_kanal"]).senden(
            "Trader Skill ist verbunden", "So sehen deine Nachrichten aus. Die Knöpfe hier sind nur ein Test.",
            knoepfe=False)
        print(f"Testnachricht an Kanal {e['ntfy_kanal']} gesendet.")
        return 0

    if b == "kaufen":
        p = kaufen(z, args.agent, args.stop, args.ziel, args.begruendung, args.news, netz.KrakenMarkt(), jetzt)
        _ablegen(z, ordner)
        print(f"✓ Gekauft (Spielgeld): {p['coin']} für {eur(p['einsatz'])} zu {kurs_fmt(p['einstieg'])} · "
              f"Stop {kurs_fmt(p['stop'])} · Ziel {kurs_fmt(p['ziel'])}")
        return 0
    if b == "abwarten":
        abwarten(z, args.agent, args.begruendung, jetzt)
        _ablegen(z, ordner)
        print(f"○ {agent_name(agent(z, args.agent))} wartet ab.")
        return 0

    if b == "pruefen":
        ereignisse = pruefen(z, netz.KrakenMarkt(), melder, jetzt, rng)
    elif b == "stopp":
        ereignisse = stoppen(z, netz.KrakenMarkt(), melder, jetzt)
    elif b == "antwort":
        wahl = args.wahl
        if not wahl:
            if z["status"] != "wartet":
                print("Es wartet nichts auf eine Antwort.")
                return 0
            antworten = netz.Ntfy(e["ntfy_server"], e["ntfy_kanal"]).antworten_seit(z["offene_antwort"]["seit"])
            gueltig = [a for a in antworten if a in ("weiter", "stopp")]
            if not gueltig:
                print("Noch keine Antwort – keine neuen Käufe, offene Positionen werden weiter geprüft.")
                return 0
            wahl = gueltig[-1]
        ereignisse = antwort_anwenden(z, wahl, netz.KrakenMarkt(), melder, jetzt, rng)
    else:  # pragma: no cover
        raise Fehler(f"Unbekannter Befehl {b}")

    _ablegen(z, ordner)
    for zeile in ereignisse or ["Nichts Neues."]:
        print(zeile)
    for w in melder.warnungen:
        print(f"⚠ {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
