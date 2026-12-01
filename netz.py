"""Netzwerk für den Trader Skill: Kurse (Kraken, nur lesen), News (RSS) und Push (ntfy).

Hier wird nichts gekauft oder verkauft – Kraken wird nur nach öffentlichen Kursen gefragt.
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

UA = {"User-Agent": "trader-skill/1.0"}
ZEITLIMIT = 15

FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
]


class NetzFehler(Exception):
    pass


def _holen(url: str, daten: bytes | None = None, kopf: dict | None = None) -> bytes:
    anfrage = urllib.request.Request(url, data=daten, headers={**UA, **(kopf or {})})
    try:
        with urllib.request.urlopen(anfrage, timeout=ZEITLIMIT) as antwort:
            return antwort.read()
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as ex:
        host = urllib.parse.urlparse(url).netloc
        raise NetzFehler(f"{host} ist nicht erreichbar ({getattr(ex, 'reason', ex)}).") from None


class KrakenMarkt:
    """Öffentliche Kraken-Kurse in EUR. Kein Konto, kein Schlüssel."""

    BASIS = "https://api.kraken.com/0/public"

    @staticmethod
    def paar(coin: str) -> str:
        coin = coin.upper()
        return ("XBT" if coin == "BTC" else "XDG" if coin == "DOGE" else coin) + "EUR"

    def _abfrage(self, pfad: str, coin: str) -> dict:
        try:
            antwort = json.loads(_holen(f"{self.BASIS}/{pfad}"))
        except json.JSONDecodeError:
            raise NetzFehler("Kraken hat unlesbare Daten geschickt.") from None
        if antwort.get("error"):
            raise NetzFehler(f"Kraken kennt {coin}/EUR nicht ({', '.join(antwort['error'])}).")
        return antwort["result"]

    def ticker(self, coins) -> dict:
        kurse = {}
        for coin in coins:
            ergebnis = self._abfrage(f"Ticker?pair={self.paar(coin)}", coin)
            t = next(iter(ergebnis.values()))
            kurse[coin.upper()] = {"bid": float(t["b"][0]), "ask": float(t["a"][0]), "last": float(t["c"][0])}
        return kurse

    def kerzen(self, coin: str, intervall_min: int) -> list:
        ergebnis = self._abfrage(f"OHLC?pair={self.paar(coin)}&interval={int(intervall_min)}", coin)
        return next(v for k, v in ergebnis.items() if k != "last")


def rss_holen() -> list:
    """Schlagzeilen aller Feeds als [{titel, link, zeit, quelle, text}]. Ein ausgefallener Feed wird übersprungen."""
    items, fehler = [], []
    for quelle, url in FEEDS:
        try:
            wurzel = ET.fromstring(_holen(url))
        except (NetzFehler, ET.ParseError) as ex:
            fehler.append(f"{quelle}: {ex}")
            continue
        for item in wurzel.iter("item"):
            titel = (item.findtext("title") or "").strip()
            datum = item.findtext("pubDate")
            try:
                zeit = parsedate_to_datetime(datum).timestamp() if datum else None
            except (TypeError, ValueError):
                zeit = None
            if titel and zeit:
                items.append({"titel": titel, "link": (item.findtext("link") or "").strip(), "zeit": zeit,
                              "quelle": quelle, "text": (item.findtext("description") or "")[:500]})
    if not items and fehler:
        raise NetzFehler("Keine News-Quelle erreichbar: " + "; ".join(fehler))
    return items


class Ntfy:
    """Push über ntfy.sh. Antworten (Weiter/Stopp) kommen über den Kanal '<kanal>-antwort' zurück."""

    def __init__(self, server: str, kanal: str):
        self.server = server.rstrip("/")
        self.kanal = kanal

    @property
    def antwort_kanal(self) -> str:
        return f"{self.kanal}-antwort"

    def senden(self, titel: str, text: str, knoepfe: bool = False) -> None:
        nachricht = {"topic": self.kanal, "title": titel, "message": text, "tags": ["chart_with_upwards_trend"]}
        if knoepfe:
            ziel = f"{self.server}/{self.antwort_kanal}"
            nachricht["actions"] = [
                {"action": "http", "label": "Weiter", "url": ziel, "method": "POST", "body": "weiter", "clear": True},
                {"action": "http", "label": "Stopp", "url": ziel, "method": "POST", "body": "stopp", "clear": True},
            ]
            nachricht["priority"] = 4
        _holen(self.server, json.dumps(nachricht).encode("utf-8"), {"Content-Type": "application/json"})

    def antworten_seit(self, seit: float) -> list:
        roh = _holen(f"{self.server}/{self.antwort_kanal}/json?poll=1&since={int(seit)}")
        antworten = []
        for zeile in roh.decode("utf-8").splitlines():
            try:
                m = json.loads(zeile)
            except json.JSONDecodeError:
                continue
            if m.get("event") == "message":
                antworten.append((m.get("message") or "").strip().lower())
        return antworten
