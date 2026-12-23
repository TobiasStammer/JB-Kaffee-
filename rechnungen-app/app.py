"""Rechnungsverwaltung mit DATEV-Export (lokal, SQLite).

Start:  py app.py   ->  http://127.0.0.1:5055
Daten:  data/rechnungen.db und data/belege/  (nicht in Git)
"""
import csv
import io
import os
import re
import hashlib
import itertools
import json
import shutil
import smtplib
import sqlite3
import threading
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from PIL import Image
from flask import (Flask, abort, flash, g, redirect, render_template_string,
                   request, send_file, url_for)
from werkzeug.utils import secure_filename

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
BELEGE = DATA / "belege"
DB = DATA / "rechnungen.db"
BELEGE.mkdir(parents=True, exist_ok=True)
PAKETE = DATA / "monatspakete"

app = Flask(__name__)
app.secret_key = "lokal-nur-auf-127.0.0.1"
app.config["MAX_CONTENT_LENGTH"] = 40 * 1024 * 1024
ERLAUBT = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff"}

# Kategorie -> Standard-Aufwandskonto (SKR03). Bei SKR04 in den Einstellungen anpassen.
KATEGORIEN = {
    "Wareneinkauf": "3400",
    "Fremdleistungen": "3100",
    "Bürobedarf": "4930",
    "Porto/Telefon/Internet": "4910",
    "Software/Hosting": "4964",
    "Reparatur/Instandhaltung": "4805",
    "Kfz-Kosten": "4530",
    "Miete/Nebenkosten": "4210",
    "Werbung": "4610",
    "Sonstiges": "4980",
}
BELEGARTEN = ["Rechnungsausgang Service", "Rechnungsausgang Verkauf", "Rechnungsausgang eBay",
              "Rechnungseingang Lieferanten", "Lieferschein", "Bestellübersicht", "WERTGARANTIE Schadenabrechnung", "WERTGARANTIE Gutschrift",
              "Kassenbuch", "Monatsjournal Kasse", "Primanota",
              "Rechnungsausgangliste", "Lastschriftavis"]
EINGANG = "Rechnungseingang Lieferanten"
LAVIS = "Lastschriftavis"   # JURA kuendigt den Lastschrifteinzug an (Rechnungen + Skonto): gehoert zu den Rechnungseingaengen ins Monatspaket
BESTELLUEBERSICHT = "Bestellübersicht"   # Shop-Bestellung zur Ausgangsrechnung (Zahlart, Gebuehr, Auszahlung); Abgleich ueber Name + Brutto
UNKLAR = "Nicht zugeordnet"
ZAHLARTEN = ("Bank", "Bar", "Karte", "Scheck")
WG_AVIS = "WERTGARANTIE Schadenabrechnung"   # Info-Schreiben: WERTGARANTIE erstattet Kundenrechnungen (kein Zahlstatus, geht aber zur Buchhaltung)
WG_GUTSCHRIFT = "WERTGARANTIE Gutschrift"    # monatliche Gutschrift (Beratungshonorar), Zahlung = Bankeingang
EINNAHME_GUTSCHRIFT = (WG_GUTSCHRIFT,)
RECHNUNGSARTEN = ("Rechnungsausgang Service", "Rechnungsausgang Verkauf", "Rechnungsausgang eBay", "Rechnungseingang Lieferanten",
                  WG_GUTSCHRIFT)
AUSGANG_RECHNUNGEN = ("Rechnungsausgang Service", "Rechnungsausgang Verkauf", "Rechnungsausgang eBay")
BELEGARTEN_ALLE = BELEGARTEN + [UNKLAR]
STANDARD_ORDNER = r"Z:\Buchhaltung\Eingang"
BANK_OHNE_BELEG = ("entgeltabrechnung",)   # Bankbuchungen, die grundsaetzlich keinen Beleg brauchen (Stichwort im Zweck/Namen)
NACHDRUCK_ORDNER = r"Z:\Buchhaltung\Nachdruck"   # Liste + PDFs der Ausgangsrechnungen zum Nachdrucken (von allen Rechnern oeffnbar)
BACKUP_ORDNER = r"Z:\Buchhaltung\Backup-Rechnungen-App"   # App und Daten liegen lokal, hierhin geht nur die Sicherung
# Zuordnungsregeln: "Belegart = stichwort, stichwort" - erste passende Zeile gewinnt.
# Gesucht wird im PDF-Text und im Dateinamen (Gross/Klein egal).
# "nr:261" = Rechnungsnummer beginnt mit 261.
STANDARD_LIEFERANTEN = """Jura Gastro = Wareneinkauf
Jura = Wareneinkauf ; lastschrift
SAD Handels | SpassAmDrucken = Bürobedarf
Amazon Business | Amazon Payments
Frank Windhorn | Windhorn
Nexi Germany | Nexi
Taunus Sparkasse = Software/Hosting
Kaffeegroßrösterei A. Joerges | Joerges | Jörges = Wareneinkauf
KaffeeTechnik Seubert = Wareneinkauf
Alexander Bürkle | Alexander Buerkle = Wareneinkauf
Amazon
REPA Italia s.r.l. a socio unico | REPA Italia
Entega | Last Mile Solutions | Threeforce = Kfz-Kosten
Ionos
Flaschenpost
DKV
BND
VW Leasing
Axa
Baloise
Böttcher
Deutsche Glasfaser
Gross
Ebay
Grover
GLS | General Logistics Systems ; abzug
Wentronic
Wertgarantie
BüroShop = Bürobedarf
büroshop24 GmbH = Bürobedarf
Uwe Rolf = Wareneinkauf
WIRmachenDRUCK | WIR machen DRUCK | wir-machen-druck = Bürobedarf
Nivona Apparate = Wareneinkauf"""
STANDARD_REGELN = """Bestellübersicht = bestellübersicht, bestelluebersicht
Primanota = primanota
Lastschriftavis = lastschriftavis
WERTGARANTIE Schadenabrechnung = schadenabrechnung, schadenregulierung
WERTGARANTIE Gutschrift = beratungshonorar, gutschrift wertgarantie, vermittlungsprovision, provisionsabrechnung
Rechnungsausgangliste = rechnungsausgangsliste, rechnungsausgangliste, ausgangsliste
Monatsjournal Kasse = monatsjournal
Kassenbuch = kassenbuch
Rechnungsausgang eBay = ebay
Rechnungsausgang Service = nr:263
Rechnungsausgang Verkauf = nr:261
Rechnungseingang Lieferanten = eingangsrechnung, lieferant"""
STATUS = ["noch nicht gesendet", "an DATEV gesendet"]   # DATEV-Stand
ZAHLUNG = ["offen", "teilweise", "bezahlt"]

SETTINGS_DEFAULT = {
    "beraternr": "", "mandantennr": "", "wj_beginn": f"{date.today().year}-01-01",
    "sachkontenlaenge": "4", "gegenkonto": "1600", "diktatkuerzel": "",
    "datev_mail": "", "smtp_host": "", "smtp_port": "587", "smtp_user": "",
    "smtp_pass": "", "absender": "",
    "erinnerung_tage": "14",       # Ausgangsrechnungen, die laenger als so viele Tage offen sind, erscheinen als Erinnerung
    "start_datum": "2026-10-01",   # Anzeige ab diesem Tag; aeltere Rechnungen nur, solange sie offen sind
    "lieferanten_zusatz": "",       # im Formular 'Rechnung bearbeiten' angelegte Lieferanten (stehen vor der Standardliste)
    "eingang_ordner": STANDARD_ORDNER, "lieferanten": STANDARD_LIEFERANTEN, "regeln": STANDARD_REGELN,
}


# ---------------------------------------------------------------- Datenbank
def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def _close(_):
    d = g.pop("db", None)
    if d:
        d.close()


def init_db():
    c = sqlite3.connect(DB)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS kassenzeilen(
        id INTEGER PRIMARY KEY AUTOINCREMENT, dokument_id INTEGER, datum TEXT, beleg TEXT, name TEXT,
        betrag REAL, zeit TEXT, rechnungsnr TEXT, UNIQUE(datum, beleg, rechnungsnr));
    CREATE TABLE IF NOT EXISTS kasse_geprueft(dokument_id INTEGER PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS kassentage(dokument_id INTEGER, datum TEXT, credit REAL, bar REAL, scheck REAL, PRIMARY KEY(dokument_id, datum));
    CREATE TABLE IF NOT EXISTS kassensturz(id INTEGER PRIMARY KEY AUTOINCREMENT, zeit TEXT, zaehlung TEXT, summe REAL, soll REAL, soll_stand TEXT, notiz TEXT);
    CREATE TABLE IF NOT EXISTS bank_ignoriert(bank_id INTEGER PRIMARY KEY, grund TEXT);
    CREATE TABLE IF NOT EXISTS bank_zuordnung(bank_id INTEGER PRIMARY KEY, rechnungsnr TEXT);
    CREATE TABLE IF NOT EXISTS quittiert(rechnungsnr TEXT PRIMARY KEY, bemerkung TEXT, am TEXT);
    CREATE TABLE IF NOT EXISTS bank(
        id INTEGER PRIMARY KEY AUTOINCREMENT, datum TEXT, betrag REAL, name TEXT, zweck TEXT,
        dokument TEXT, schluessel TEXT UNIQUE);
    CREATE TABLE IF NOT EXISTS zahlungen(
        id INTEGER PRIMARY KEY AUTOINCREMENT, quelle TEXT, datum TEXT, betrag REAL, rechnungsnr TEXT, info TEXT, bank_id INTEGER);
    CREATE TABLE IF NOT EXISTS rechnungen(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        datum TEXT, lieferant TEXT, rechnungsnr TEXT,
        brutto REAL, mwst_satz REAL DEFAULT 19,
        kategorie TEXT, konto TEXT, status TEXT DEFAULT 'noch nicht gesendet',
        notiz TEXT, datei TEXT, guid TEXT,
        angelegt TEXT, gesendet TEXT);
    """)
    try:
        c.execute("ALTER TABLE rechnungen ADD COLUMN zahlung TEXT DEFAULT 'offen'")
    except sqlite3.OperationalError:
        pass
    # frueher mischte 'status' Zahlung und DATEV-Stand
    c.execute("UPDATE rechnungen SET zahlung='bezahlt', status='noch nicht gesendet' WHERE status='bezahlt'")
    c.execute("UPDATE rechnungen SET status='noch nicht gesendet' WHERE status='offen'")
    try:  # Zahlart je Kassenbuch-Zeile: bestehende Kassenbuecher werden dafuer neu eingelesen
        c.execute("ALTER TABLE kassenzeilen ADD COLUMN zahlart TEXT")
        c.execute("DELETE FROM kasse_geprueft")
        c.execute("DELETE FROM kassenzeilen")
    except sqlite3.OperationalError:
        pass
    for spalte in ("skonto_bis TEXT", "skonto_zahl REAL", "skonto_v2 INTEGER", "lastschrift INTEGER", "zu_rechnung TEXT", "inhalt_geprueft INTEGER", "pn_geprueft INTEGER"):  # Skonto-Frist und Zahlbetrag laut Rechnung
        try:
            c.execute(f"ALTER TABLE rechnungen ADD COLUMN {spalte}")
        except sqlite3.OperationalError:
            pass
    alt = c.execute("SELECT sql FROM sqlite_master WHERE name='kassentage'").fetchone()[0]
    if "PRIMARY KEY(dokument_id, datum)" not in alt:  # ein PDF kann mehrere Kassentage enthalten (Sa + Mo): neu einlesen
        c.execute("DROP TABLE kassentage")
        c.execute("CREATE TABLE kassentage(dokument_id INTEGER, datum TEXT, credit REAL, bar REAL, scheck REAL, "
                  "PRIMARY KEY(dokument_id, datum))")
        c.execute("DELETE FROM kasse_geprueft")
        c.execute("DELETE FROM kassenzeilen")
    for spalte in ("bestand REAL",):  # Kassenbestand laut Kassenbuch-PDF
        try:
            c.execute(f"ALTER TABLE kassentage ADD COLUMN {spalte}")
        except sqlite3.OperationalError:
            pass
    try:  # vorgemerkte (noch nicht gebuchte) Umsaetze zaehlen nicht als Zahlung
        c.execute("ALTER TABLE bank ADD COLUMN vorgemerkt INTEGER DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    try:  # Skonto-Prozent laut Rechnungstext (NULL = noch nicht gelesen)
        c.execute("ALTER TABLE rechnungen ADD COLUMN skonto REAL")
    except sqlite3.OperationalError:
        pass
    try:
        c.execute("ALTER TABLE zahlungen ADD COLUMN zahlart TEXT")
    except sqlite3.OperationalError:
        pass
    for spalte in ("zahl_am TEXT", "zahl_quelle TEXT", "zahl_art TEXT"):
        try:
            c.execute(f"ALTER TABLE rechnungen ADD COLUMN {spalte}")
        except sqlite3.OperationalError:
            pass
    try:
        c.execute("ALTER TABLE rechnungen ADD COLUMN hash TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        c.execute("ALTER TABLE rechnungen ADD COLUMN belegart TEXT DEFAULT 'Rechnungseingang Lieferanten'")
    except sqlite3.OperationalError:
        pass
    # Pruefsumme fuer aeltere Belege nachtragen, damit der Doppelt-Schutz auch sie erkennt
    for rid, datei in c.execute("SELECT id, datei FROM rechnungen WHERE hash IS NULL AND datei IS NOT NULL").fetchall():
        pf = BELEGE / datei
        if pf.exists():
            c.execute("UPDATE rechnungen SET hash=? WHERE id=?", (hashlib.sha1(pf.read_bytes()).hexdigest(), rid))
    c.commit()
    c.close()


def settings():
    s = dict(SETTINGS_DEFAULT)
    for r in db().execute("SELECT k, v FROM settings"):
        s[r["k"]] = r["v"]
    return s


def netto(brutto, satz):
    return round(brutto / (1 + satz / 100), 2) if satz else round(brutto, 2)


# ---------------------------------------------------------------- Oberfläche
CSS = """
@font-face{font-family:'Source Sans 3';font-weight:400;font-display:swap;src:url(/static/fonts/source-sans-3-latin-400.woff2) format('woff2')}
@font-face{font-family:'Source Sans 3';font-weight:600;font-display:swap;src:url(/static/fonts/source-sans-3-latin-600.woff2) format('woff2')}
@font-face{font-family:'Source Sans 3';font-weight:700;font-display:swap;src:url(/static/fonts/source-sans-3-latin-700.woff2) format('woff2')}
:root{--accent:#334155;--accentd:#1e293b;--dark:#4a4a4a;--line:#d8d8d8;--soft:#f0efec;--head:#2b2b2b}
body{font-family:'Source Sans 3','Source Sans Pro',system-ui,'Segoe UI',sans-serif;margin:0;background:#e3e5ea;color:#1c1c1c;line-height:1.5}
h1,h2,h3,th,button,.btn,label{font-family:Tahoma,Arial,sans-serif}
h2,h3{color:var(--head);margin:0 0 10px} h3{font-size:15px;margin-top:18px}
.top{background:#fff;border-bottom:1px solid var(--line);text-align:center;padding:14px 16px 12px}
.top b{font-family:Tahoma,Arial,sans-serif;font-size:19px;color:var(--head);letter-spacing:.01em}
.top small{display:block;font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:var(--accent);font-weight:700;margin-top:2px}
nav.band{background:var(--dark);position:sticky;top:0;z-index:90}
nav.band ul{list-style:none;margin:0 auto;padding:0;max-width:1200px;display:flex;flex-wrap:wrap;justify-content:center;align-items:center;gap:2px;font-family:Tahoma,Arial,sans-serif}
nav.band a{display:block;color:#c9c9c9;font-weight:400;font-size:14px;line-height:1.2;padding:12px 14px;text-decoration:none;white-space:nowrap}
nav.band a:hover,nav.band a:focus{color:#fff}
nav.band a.on{color:#fff;font-weight:700}
main{max-width:1160px;margin:22px auto;padding:0 16px}
a{color:var(--accent)}
table{border-collapse:collapse;width:100%;background:#fff;border:1px solid var(--line)}
th,td{padding:8px 11px;border-bottom:1px solid #e6e6e6;text-align:left;font-size:14px}
th{background:var(--soft);color:var(--head);font-size:13px} td.r,th.r{text-align:right;font-variant-numeric:tabular-nums}
tr:hover td{background:#fafafa}
.card{background:#fff;padding:18px 22px;margin-bottom:18px;border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:6px}
details.bank{background:#fff;border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:6px;margin-bottom:10px;padding:0 18px}
details.bank>summary{cursor:pointer;font:600 14px Tahoma,Arial,sans-serif;color:var(--head);padding:9px 0}
details.bank[open]{padding-bottom:14px}details.bank[open]>summary{border-bottom:1px solid var(--line);margin-bottom:10px}
form.kein-rahmen{background:none;border:0;padding:0;margin:0}
label{display:block;font-size:13px;margin:10px 0 3px;font-weight:700;color:var(--head)}
input,select,textarea{padding:8px 9px;font-size:15px;font-family:inherit;width:100%;box-sizing:border-box;border:1px solid #c7c9cf;border-radius:4px;background:#fff}
input:focus,select:focus,textarea:focus{outline:2px solid var(--accent);outline-offset:-1px}
input[type=checkbox]{width:auto}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:0 16px}
button,.btn{background:var(--accent);color:#fff;border:1px solid var(--accent);padding:10px 20px;border-radius:3px;font-size:14px;line-height:20px;font-weight:700;cursor:pointer;text-decoration:none;display:inline-block;box-sizing:border-box;white-space:nowrap;vertical-align:middle}
button:hover,.btn:hover{background:var(--accentd)}
button.sek,.btn.sek{background:#fff;color:var(--accent);border:1px solid var(--accent)}
button.sek:hover,.btn.sek:hover{background:var(--soft)}
.msg{padding:11px 15px;margin-bottom:14px;background:var(--soft);border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:6px}
.st-neu{color:#6b7178}.st-an{color:var(--accent);font-weight:600}.z-offen{color:#b45309;font-weight:600}.z-teilweise{color:#1d4ed8;font-weight:600}.z-bezahlt{color:#047857;font-weight:600}
small{color:#6b7178} code{background:var(--soft);padding:1px 5px;border-radius:3px}
@media(max-width:700px){nav.band a{padding:10px 8px;font-size:13px}}
"""

LAYOUT = """<!doctype html><html lang=de><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Rechnungen</title>
<link rel="icon" type="image/png" href="/static/icon.png"><link rel="shortcut icon" href="/static/icon.ico">
<style>{{css|safe}}</style>
<div class=top><b>Rechnungen &amp; DATEV</b><small>kaffeetechniker.de</small></div>
<nav class=band><ul>
<li><a href="{{url_for('index')}}" class="{{'on' if request.endpoint in ('index','bearbeiten') else ''}}">Übersicht</a></li>
<li><a href="{{url_for('kasse_seite')}}" class="{{'on' if request.endpoint=='kasse_seite' else ''}}">Kasse</a></li>
<li><a href="{{url_for('bank_seite')}}" class="{{'on' if request.endpoint=='bank_seite' else ''}}">Bank</a></li>
<li><a href="{{url_for('op_seite')}}" class="{{'on' if request.endpoint=='op_seite' else ''}}">OP</a></li>
<li><a href="{{url_for('zahlungen_seite')}}" class="{{'on' if request.endpoint=='zahlungen_seite' else ''}}">Zahlungen</a></li>
<li><a href="{{url_for('abgleich')}}" class="{{'on' if request.endpoint=='abgleich' else ''}}">Abgleich</a></li>
<li><a href="{{url_for('lieferscheine_seite')}}" class="{{'on' if request.endpoint=='lieferscheine_seite' else ''}}">Lieferscheine</a></li>
<li><a href="{{url_for('monat')}}" class="{{'on' if request.endpoint=='monat' else ''}}">Monatsunterlagen</a></li>
<li><a href="{{url_for('einstellungen')}}" class="{{'on' if request.endpoint=='einstellungen' else ''}}">Einstellungen</a></li>
</ul></nav><main>
{% for m in get_flashed_messages() %}<div class=msg>{{m}}</div>{% endfor %}
{{body|safe}}</main>
<script>
/* Karten mit Ueberschrift (h2) wie auf der Bank-Seite aufklappbar machen (nur auf Seiten mit mind. 2 solcher Karten) */
(function(){
  var karten=[].filter.call(document.querySelectorAll('.card'),function(c){
    var h=c.firstElementChild; return h&&h.tagName==='H2'&&!c.closest('details');});
  if(karten.length>=2) karten.forEach(function(c){
    var h=c.firstElementChild, d=document.createElement('details'), s=document.createElement('summary');
    d.className='bank';
    s.textContent=h.textContent.trim(); h.remove();
    if(c.tagName==='FORM'){ c.className='kein-rahmen'; while(c.firstChild)d.appendChild(c.firstChild); d.insertBefore(s,d.firstChild); c.appendChild(d); }
    else { while(c.firstChild)d.appendChild(c.firstChild); d.insertBefore(s,d.firstChild); c.replaceWith(d); }
  });
  /* Start: alles eingeklappt; beim Wiederoeffnen so, wie es zuletzt war (je Seite im Browser gemerkt) */
  var KEY='rechnungen-offen', alle={};
  try{ alle=JSON.parse(localStorage.getItem(KEY)||'{}'); }catch(e){}
  var seite=location.pathname, offen=alle[seite]||[];
  var det=[].slice.call(document.querySelectorAll('details.bank'));
  function schluessel(d){ var t=d.firstElementChild.textContent.trim(), i=t.search(/ [(][0-9]+[)]/); return i<0?t:t.slice(0,i); }
  det.forEach(function(d){
    d.open = offen.indexOf(schluessel(d))>=0;
    d.addEventListener('toggle',function(){
      alle[seite]=det.filter(function(x){return x.open;}).map(schluessel);
      try{ localStorage.setItem(KEY,JSON.stringify(alle)); }catch(e){}
    });
  });
  /* Link wie #pruefen oeffnet den Abschnitt */
  function sprung(){ var e=location.hash&&document.querySelector(location.hash); if(e&&e.tagName==='DETAILS'){ e.open=true; e.scrollIntoView(); } }
  sprung(); window.addEventListener('hashchange',sprung);
})();
</script></html>"""


def page(body_tpl, **ctx):
    body = render_template_string(body_tpl, **ctx)
    return render_template_string(LAYOUT, css=CSS, body=body)


INDEX = """
<form method=get class=card style="display:flex;gap:12px;align-items:end">
 <div style="flex:1"><label>Suche</label><input name=q value="{{q}}" placeholder="Lieferant, Nummer, Notiz"></div>
 <div><label>Monat</label><input type=month name=monat value="{{monat}}"></div>
 <div><label>Belegart</label><select name=belegart><option value="">alle</option>
  {% for b in BELEGARTEN %}<option {{'selected' if b==belegart}}>{{b}}</option>{% endfor %}</select></div>
 <div><label>Zahlung</label><select name=zahlung><option value="">alle</option>
  <option value="unbezahlt" {{'selected' if zahlung=='unbezahlt'}}>nur offene (offen + teilweise)</option>
  {% for z in ZAHLUNG %}<option {{'selected' if z==zahlung}}>{{z}}</option>{% endfor %}</select></div>
 <div><label>Zahlart</label><select name=zahlart><option value="">alle</option>
  {% for a in ZAHLARTEN %}<option {{'selected' if a==zahlart}}>{{a}}</option>{% endfor %}</select></div>
 <button>Filtern</button>
 {% if zahlung=='unbezahlt' %}<a class="btn sek" href="{{url_for('index',monat=monat,belegart=belegart)}}">Alle zeigen</a>
 {% else %}<a class="btn sek" href="{{url_for('index',zahlung='unbezahlt',monat=monat,belegart=belegart)}}">Nur offene</a>{% endif %}</form>
<form method=post action="{{url_for('eingang_jetzt')}}" class=card style="display:flex;gap:14px;align-items:center">
 <span style="flex:1">Eingangsordner: <code>{{ordner}}</code>
 {% if pruefen %} &middot; <a href="#pruefen"><b style="color:#b91c1c">{{pruefen|length}} zu prüfen</b></a>{% endif %}
 {% if erinnerung %} &middot; <a href="{{url_for('op_seite')}}#erinnerung"><b style="color:#b45309">{{erinnerung|length}} Rechnung{{'en' if erinnerung|length>1}} überfällig</b></a>{% endif %}
 {% if skonto_n %} &middot; <a href="{{url_for('bank_seite')}}#skonto"><b style="color:{{'#b91c1c' if skonto_dringend else '#b45309'}}">{{skonto_n}} Skonto-Fristen{% if skonto_dringend %} ({{skonto_dringend}} dringend){% endif %}</b></a>{% endif %}
 {% if unklar %} &middot; <a href="{{url_for('index',belegart=UNKLAR)}}"><b style="color:#b45309">{{unklar}} nicht zugeordnet</b></a>{% endif %}
 {% if ausg_fehlt %} &middot; <a href="{{url_for('abgleich')}}"><b style="color:#b91c1c">{{ausg_fehlt}} Ausgangsrechnungen fehlen</b></a>{% endif %}</span>
 <button formaction="{{url_for('scan_start')}}" title="Öffnet den Scanner (Papiereinzug); danach &bdquo;Fertig &ndash; ablegen&ldquo;">&#128424; Neue Rechnung scannen</button>
 <button class=sek>Jetzt einlesen</button>
 <button class=sek formaction="{{url_for('neu_pruefen')}}">Neu prüfen</button></form>
{% if pruefen %}<details class=bank id=pruefen style="border-left-color:#b91c1c"><summary style="color:#b91c1c">Zu prüfen ({{pruefen|length}})</summary>
<p><small>Bei diesen Belegen kann etwas nicht stimmen (falsch eingeordnet, Betrag oder Nummer fehlt). Mit „Bearbeiten“ korrigieren oder auf der Bank-Seite „Aktualisieren“ klicken.</small></p>
<table><tr><th>Datum</th><th>Belegart</th><th>Lieferant</th><th>Rg.-Nr.</th><th class=r>Brutto</th><th>Hinweis</th><th></th></tr>
{% for r in pruefen %}<tr><td>{{r.datum}}</td><td><small>{{r.belegart}}</small></td><td>{{r.lieferant}}</td><td>{{r.rechnungsnr}}</td>
<td class=r>{{'%.2f'|format(r.brutto)|replace('.',',')}}</td><td style="color:#b91c1c">{{r.probleme|join('; ')}}</td>
<td><a href="{{url_for('bearbeiten',rid=r.id)}}"><b>prüfen / bearbeiten</b></a> <small>(mit PDF)</small>
{% if r.brutto==0 and r.rechnungsnr and r.belegart=='Rechnungseingang Lieferanten' %}<form method=post action="{{url_for('null_ok',rid=r.id)}}" style="margin-top:4px" onsubmit="return confirm('Diese Rechnung wirklich mit 0,00 € verbuchen?')"><button class=sek>0,00 € ist richtig &ndash; so verbuchen</button></form>{% endif %}</td></tr>{% endfor %}</table></details>{% endif %}
{% if doppelte %}<div class=card style="border-left-color:#b91c1c"><b style="color:#b91c1c">Doppelte Belege</b>
 &ndash; dieselbe Rechnung ist mehrfach abgelegt ({{doppelte|length}}):
 {% for g in doppelte %}<div style="margin:6px 0;display:flex;gap:10px;flex-wrap:wrap;align-items:center">{% for r in g %}<span><a href="{{url_for('bearbeiten',rid=r.id)}}">#{{r.id}} {{r.rechnungsnr or r.lieferant}} ({{r.datum}}{{', '~r.notiz.split(' | ')[0] if r.notiz}})</a>{% if not loop.first %}
 <form method=post action="{{url_for('loeschen',rid=r.id)}}" style="display:inline" onsubmit="return confirm('Doppeltes Exemplar #{{r.id}} wirklich löschen?')"><button class=sek>dieses löschen</button></form>{% else %} <small>(behalten)</small>{% endif %}</span>{% endfor %}</div>{% endfor %}
 <small>Das jeweils erste Exemplar bleibt, das zweite kannst du hier löschen. Erkannt an Belegart, Rechnungsnummer und Betrag bzw. gleicher Datei.</small></div>{% endif %}
<form method=post action="{{url_for('export')}}">
<details class=bank><summary>Belege ({{rows|length}}){% if summen|length<2 %} &ndash; {{'%.2f'|format(sb)|replace('.',',')}} &euro;{% endif %}</summary>
<table><tr><th></th><th>Datum</th><th>Belegart</th><th>Lieferant</th><th>Rechnungsnr.</th><th>Kategorie</th>
<th class=r>Brutto</th><th>Zahlung</th><th>Bezahlt am</th><th>Zahlart</th><th>Beleg</th><th></th></tr>
{% for r in rows %}<tr>
 <td><input type=checkbox name=ids value="{{r.id}}" style="width:auto" {{'checked' if r.status!='an DATEV gesendet' and r.belegart not in ('Kassenbuch','Monatsjournal Kasse','Primanota','Rechnungsausgangliste','Lieferschein','Bestellübersicht')}}></td>
 <td>{{r.datum}}</td><td><small>{{r.belegart}}</small></td><td>{{r.lieferant}}</td><td>{{r.rechnungsnr}}{% if r.belegart in ('Lieferschein','Bestellübersicht') %}{% if r.zu_rechnung and r.zu_rechnung!="-" %}<br><small>&rarr; Rechnung {{r.zu_rechnung}}</small>{% elif r.belegart=='Bestellübersicht' %}<br><small style="color:#b45309">keiner Rechnung zugeordnet</small>{% endif %}{% endif %}</td><td>{% if r.belegart not in ('Lieferschein','Bestellübersicht') %}{{r.kategorie}} <small>({{r.konto}})</small>{% endif %}</td>
 <td class=r>{{'%.2f'|format(r.brutto)|replace('.',',')}}</td>
 {% if r.belegart in RECHNUNGSARTEN %}<td class="z-{{r.zahlung or 'offen'}}">{{r.zahlung or 'offen'}}{% if r.zahlung!='bezahlt' and r.skonto and r.skonto_bis and r.skonto_bis>=heute and not r.lastschrift and r.lieferant not in lastschrift_lief %}<br><small style="color:#b45309">Skonto {{'%g'|format(r.skonto)|replace('.',',')}} % bis {{r.skonto_bis[8:]}}.{{r.skonto_bis[5:7]}}.</small>{% endif %}</td>
 <td>{% if r.zahl_am %}{{r.zahl_am[8:]}}.{{r.zahl_am[5:7]}}.{{r.zahl_am[:4]}}{% endif %}</td>
 <td>{{r.zahl_art or ''}}</td>
 {% else %}<td>&ndash;</td><td></td><td></td>{% endif %}
 <td>{% if r.datei %}<a href="{{url_for('beleg',rid=r.id)}}" target=_blank>öffnen</a>{% else %}<small>fehlt</small>{% endif %}</td>
 <td><a href="{{url_for('bearbeiten',rid=r.id)}}">bearbeiten</a></td></tr>
{% else %}<tr><td colspan=12>Noch keine Rechnungen.</td></tr>{% endfor %}
{% if summen|length<2 %}<tr><th colspan=6 class=r>Summe ({{rows|length}})</th>
<th class=r>{{'%.2f'|format(sb)|replace('.',',')}}</th><th colspan=5></th></tr>{% endif %}</table>
{% if summen|length>1 %}<table style="margin-top:14px;max-width:560px"><tr><th>Summe je Belegart</th><th class=r>Anzahl</th>
<th class=r>Brutto</th></tr>
{% for z in summen %}<tr><td>{{z.art}}</td><td class=r>{{z.n}}</td>
<td class=r>{{'%.2f'|format(z.brutto)|replace('.',',')}}</td></tr>{% endfor %}</table>{% endif %}
<p style="display:flex;gap:10px">
<button name=aktion value=zip>DATEV-Export (ZIP) für markierte</button>
<button class=sek name=aktion value=mail>Per E-Mail an DATEV senden</button></p>
<small>Markierte Rechnungen werden exportiert und danach als „an DATEV gesendet“ gekennzeichnet.</small>
</details></form>"""

FORM = """
<form method=post enctype=multipart/form-data class=card>
<h2>{{'Rechnung bearbeiten' if r.id else 'Neue Rechnung'}}</h2>
{% if r.belegart=='Bestellübersicht' and r.notiz %}<p style="margin:0 0 10px"><small>{{r.notiz}}</small></p>{% endif %}
<div class=grid>
<div><label>Belegart</label><select name=belegart>
 {% for b in BELEGARTEN %}<option {{'selected' if b==r.belegart}}>{{b}}</option>{% endfor %}</select></div>
<div><label>Rechnungsdatum</label><input type=date name=datum value="{{r.datum}}" required></div>
<div><label>Lieferant</label><input name=lieferant value="{{r.lieferant}}" list=lief required
 onchange="var ok=[].some.call(document.querySelectorAll('#lief option'),function(o){return o.value===this.value}.bind(this)); this.form.lief_neu.checked=!ok&&this.value!=='';"><datalist id=lief>{% for l in LIEFERANTEN %}<option value="{{l}}">{% endfor %}</datalist>
<select onchange="if(this.value){this.form.lieferant.value=this.value;this.form.lief_neu.checked=false;}" style="margin-top:6px"><option value="">&ndash; vorhandenen Lieferanten zuordnen &ndash;</option>{% for l in LIEFERANTEN %}<option>{{l}}</option>{% endfor %}</select>
<label style="font-weight:normal;display:flex;gap:6px;align-items:center;margin-top:6px"><input type=checkbox name=lief_neu value=1 style="width:auto"> als neuen Lieferanten anlegen (Kategorie wie rechts)</label>
<input name=lief_alias placeholder="Alias, z. B. Name auf Kontoauszug/PDF (optional)" style="margin-top:4px"></div>
<div><label>Rechnungsnummer</label><input name=rechnungsnr value="{{r.rechnungsnr}}"></div>
<div><label>Bruttobetrag (€, nur Rechnungseingang nötig)</label><input name=brutto value="{{'%.2f'|format(r.brutto)|replace('.',',') if r.brutto else ''}}"></div>
<div><label>MwSt.-Satz</label><select name=mwst_satz>
 {% for s in (19,7,0) %}<option value="{{s}}" {{'selected' if r.mwst_satz==s}}>{{s}} %</option>{% endfor %}</select></div>
<div><label>Kategorie</label><select name=kategorie>
 {% for k,v in KAT.items() %}<option {{'selected' if k==r.kategorie}}>{{k}}</option>{% endfor %}</select></div>
<div><label>Aufwandskonto (leer = Standard der Kategorie)</label><input name=konto value="{{r.konto or ''}}"></div>
<div><label>Zahlung (aus Kassenbuch/Kontoauszug)</label><input disabled value="{{r.zahlung or 'offen'}}{{' – '~(r.zahl_art or r.zahl_quelle)~' '~r.zahl_am if r.zahl_am else ''}}"></div>
{% if r.belegart in ('Lieferschein','Bestellübersicht') %}<div><label>Gehört zu Rechnung</label><select name=zu_rechnung><option value="">&ndash; keiner Rechnung zugeordnet &ndash;</option>
{% for k in AUSWAHL %}<option value="{{k.rechnungsnr}}" {{'selected' if k.rechnungsnr==r.zu_rechnung}}>{{k.lieferant}} &middot; {{k.rechnungsnr}} &middot; {{k.datum}} &middot; {{'%.2f'|format(k.brutto)|replace('.',',')}} &euro;</option>{% endfor %}</select></div>{% endif %}
<div><label>DATEV-Stand</label><select name=status>{% for s in STATUS %}<option {{'selected' if s==r.status}}>{{s}}</option>{% endfor %}</select></div>
</div>
<label>Notiz</label><textarea name=notiz rows=2>{{r.notiz or ''}}</textarea>
<label>Beleg (PDF/JPG/PNG){{' – vorhanden, neue Datei ersetzt sie' if r.datei}}</label><input type=file name=datei accept=".pdf,.jpg,.jpeg,.png,.tif,.tiff">
<p><button>Speichern</button> <a class="btn sek" href="{{url_for('index')}}">Abbrechen</a></p>
</form>
{% if LIEFERSCHEINE %}<div class=card><b>Zugehörige Unterlagen (Lieferscheine, Bestellübersicht)</b><ul style="margin:6px 0 0 18px">
{% for l in LIEFERSCHEINE %}<li>{{l.belegart}}: <a href="{{url_for('bearbeiten',rid=l.id)}}">{{l.rechnungsnr}}</a> ({{l.lieferant}}, {{l.datum}}) &middot; <a href="{{url_for('beleg',rid=l.id)}}" target=_blank>PDF</a></li>{% endfor %}</ul></div>{% endif %}
{% if r.id and r.datei %}<div class=card id=beleg><b>Beleg</b> &nbsp;<a href="{{url_for('beleg',rid=r.id)}}" target=_blank><small>in neuem Fenster öffnen</small></a>
<iframe src="{{url_for('beleg',rid=r.id)}}" style="width:100%;height:1100px;border:1px solid var(--line);margin-top:8px;background:#fff"></iframe></div>{% endif %}
{% if r.id %}<form method=post action="{{url_for('loeschen',rid=r.id)}}" onsubmit="return confirm('Rechnung wirklich löschen?')"><button class=sek>Löschen</button></form>{% endif %}"""

EINST = """
<form method=post class=card><h2>Einstellungen</h2>
<h3>DATEV</h3><div class=grid>
<div><label>Beraternummer</label><input name=beraternr value="{{s.beraternr}}" required></div>
<div><label>Mandantennummer</label><input name=mandantennr value="{{s.mandantennr}}" required></div>
<div><label>Beginn Wirtschaftsjahr</label><input type=date name=wj_beginn value="{{s.wj_beginn}}"></div>
<div><label>Sachkontenlänge</label><input name=sachkontenlaenge value="{{s.sachkontenlaenge}}"></div>
<div><label>Gegenkonto (Verbindlichkeiten, SKR03: 1600)</label><input name=gegenkonto value="{{s.gegenkonto}}"></div>
<div><label>Diktatkürzel (optional)</label><input name=diktatkuerzel value="{{s.diktatkuerzel}}"></div></div>
<h3>E-Mail-Versand an „DATEV Belege online“ (optional)</h3><div class=grid>
<div><label>Belege-Mail-Adresse des Mandanten</label><input name=datev_mail value="{{s.datev_mail}}"></div>
<div><label>Absender-Adresse</label><input name=absender value="{{s.absender}}"></div>
<div><label>SMTP-Server</label><input name=smtp_host value="{{s.smtp_host}}"></div>
<div><label>SMTP-Port</label><input name=smtp_port value="{{s.smtp_port}}"></div>
<div><label>SMTP-Benutzer</label><input name=smtp_user value="{{s.smtp_user}}"></div>
<div><label>SMTP-Passwort</label><input type=password name=smtp_pass value="{{s.smtp_pass}}"></div></div>
<h3>Automatischer Eingang (Kassensoftware &rarr; PDF)</h3>
<label>Erinnerung: Ausgangsrechnungen anzeigen, die länger als so viele Tage offen sind</label><input name=erinnerung_tage value="{{s.erinnerung_tage}}" style="max-width:120px">
<label>Eingangsordner (hier speicherst du die PDFs aus der Kasse ab)</label><input name=eingang_ordner value="{{s.eingang_ordner}}">
<label>Weitere Lieferanten (im Formular „Rechnung bearbeiten“ angelegt, gelten vor der Liste unten; gleiches Zeilenformat)</label>
<textarea name=lieferanten_zusatz rows=3>{{s.lieferanten_zusatz}}</textarea>
<label>Lieferanten (eine Zeile je Lieferant: <code>Name | Alias = Kategorie ; abzug</code> &ndash; Alias = weiterer Name im PDF/auf dem Kontoauszug,
<code>abzug</code> = Zahlung darf niedriger sein als die Rechnung, z. B. GLS verrechnet Gutschriften; längere Namen zuerst, z. B. „Jura Gastro“ vor „Jura“)</label>
<textarea name=lieferanten rows=8>{{s.lieferanten}}</textarea>
<label>Zuordnungsregeln (eine Zeile je Belegart: <code>Belegart = stichwort, stichwort</code>; oberste passende Zeile gewinnt)</label>
<textarea name=regeln rows=8 style="font-family:monospace">{{s.regeln}}</textarea>
<small>Alles bleibt lokal in data/rechnungen.db auf diesem Rechner.</small>
<p><button>Speichern</button></p></form>"""


# ---------------------------------------------------------------- Routen
def lade(rid):
    r = db().execute("SELECT * FROM rechnungen WHERE id=?", (rid,)).fetchone()
    if not r:
        abort(404)
    return r


STAND = str(os.path.getmtime(__file__))


@app.route("/__stand")
def stand():
    """Versionskennung (Aenderungszeit von app.py); der Starter prueft damit, ob der laufende Server aktuell ist."""
    return STAND


def ausgang_ueberfaellig():
    """Ausgangsrechnungen (Service/Verkauf), die seit mehr als N Tagen (Einstellung, Standard 14) offen oder nur teilweise bezahlt sind."""
    try:
        tage = int(settings().get("erinnerung_tage") or 14)
    except ValueError:
        tage = 14
    grenze = (date.today() - timedelta(days=tage)).isoformat()
    pay = zahlungsstand()
    out = []
    for r in db().execute("SELECT id, datum, lieferant, rechnungsnr, brutto, zahlung FROM rechnungen WHERE belegart IN (?,?) "
                          "AND COALESCE(zahlung,'offen')<>'bezahlt' AND datum<=? AND ABS(COALESCE(brutto,0))>0.004 "
                          "ORDER BY datum, id", AUSGANG_RECHNUNGEN[:2] + (grenze,)):
        bezahlt = (pay.get(r["rechnungsnr"]) or {}).get("summe", 0)
        rest = round(abs(r["brutto"]) - bezahlt, 2)
        if rest <= 0.01:
            continue
        out.append(dict(r, tage=(date.today() - date.fromisoformat(r["datum"])).days, rest=rest, bezahlt=bezahlt))
    return out


LS_SEITE = """
<style>details.bank{background:#fff;border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:6px;margin-bottom:10px;padding:0 18px}details.bank>summary{cursor:pointer;font:600 14px Tahoma,Arial,sans-serif;color:var(--head);padding:9px 0}details.bank[open]{padding-bottom:14px}details.bank[open]>summary{border-bottom:1px solid var(--line);margin-bottom:10px}</style>
<form method=get class=card style="display:flex;gap:12px;align-items:end;flex-wrap:wrap">
 <div><label>Hersteller</label><select name=hersteller onchange="this.form.submit()"><option value="">alle</option>
  {% for h in hersteller_liste %}<option {{'selected' if h==hersteller}}>{{h}}</option>{% endfor %}</select></div>
 <div style="flex:1"><label>Suche (Hersteller oder Lieferschein-Nr.)</label><input name=q value="{{q}}"></div>
 <button>Filtern</button> <a class="btn sek" href="{{url_for('lieferscheine_seite')}}">Zurücksetzen</a>
 <button type=submit formmethod=post formaction="{{url_for('aktualisieren')}}" name=zurueck value="{{request.full_path.rstrip('?')}}" class="sek noprint">&#8635; Aktualisieren</button>
 <button type=submit formmethod=post formaction="{{url_for('scan_start')}}" title="Öffnet den Scandialog des Brother-Scanners">&#128424; Neues Dokument scannen</button></form>
{% if scan_wartend %}<div class=card style="border-left-color:#b45309;display:flex;gap:12px;align-items:center;flex-wrap:wrap">
 <b style="color:#b45309">{{scan_wartend}} gescannte Seite{{'n' if scan_wartend>1}} warte{{'n' if scan_wartend>1 else 't'}} noch auf das Ablegen.</b>
 <form method=post style="display:flex;gap:8px;margin:0"><button formaction="{{url_for('scan_fertig')}}">&#10003; Fertig &ndash; ablegen</button>
 <a class="btn sek" href="{{url_for('scan_seite')}}">Ansehen / weitere Seite</a></form></div>{% endif %}
{% if unbekannt %}<details class=bank open style="border-left-color:#b45309"><summary style="color:#b45309">Hersteller nicht erkannt ({{unbekannt|length}})</summary>
<p><small>Bei diesen Lieferscheinen konnte kein Hersteller gelesen werden. Mit &bdquo;bearbeiten&ldquo; den Hersteller eintragen.</small></p>
<table>{% for l in unbekannt %}<tr><td>{{l.datum[8:]}}.{{l.datum[5:7]}}.{{l.datum[:4]}}</td><td><a href="{{url_for('beleg',rid=l.id)}}" target=_blank>{{l.rechnungsnr}}</a></td>
<td><a href="{{url_for('bearbeiten',rid=l.id)}}">bearbeiten</a></td></tr>{% endfor %}</table></details>{% endif %}
{% if warten %}<details class=bank open style="border-left-color:#b45309"><summary style="color:#b45309">Seriennummernlisten ohne Lieferschein ({{warten|length}})</summary>
<p><small>Diese Listen warten im Ordner <code>Lieferscheine/_Seriennummern offen</code>, bis der zugehörige Lieferschein im Eingang erscheint:</small></p>
<ul>{% for w in warten %}<li>{{w}}</li>{% endfor %}</ul></details>{% endif %}
<details class=bank open><summary>Lieferscheine ({{liste|length}})</summary>
<table><tr><th>Datum</th><th>Hersteller</th><th>Lieferschein</th><th></th></tr>
{% for l in liste %}<tr><td>{{l.datum[8:]}}.{{l.datum[5:7]}}.{{l.datum[:4]}}</td><td>{{l.lieferant}}</td>
<td><a href="{{url_for('beleg',rid=l.id)}}" target=_blank>{{l.rechnungsnr}}</a>{% if l.zu_rechnung and l.zu_rechnung!='-' %} <small>&rarr; Rechnung {{l.zu_rechnung}}</small>{% endif %}</td>
<td><a href="{{url_for('bearbeiten',rid=l.id)}}">bearbeiten</a></td></tr>
{% else %}<tr><td colspan=4>Keine Lieferscheine gefunden.</td></tr>{% endfor %}</table></details>"""


@app.route("/lieferscheine")
def lieferscheine_seite():
    q = request.args.get("q", "").strip().lower()
    hersteller = request.args.get("hersteller", "")
    alle = [dict(r) for r in db().execute("SELECT id, datum, lieferant, rechnungsnr, zu_rechnung FROM rechnungen WHERE belegart='Lieferschein' "
                                          "ORDER BY datum DESC, id DESC")]
    hersteller_liste = sorted({l["lieferant"] for l in alle if l["lieferant"]}, key=_norm)
    liste = [l for l in alle if (not hersteller or l["lieferant"] == hersteller)
             and (not q or q in f"{l['lieferant']} {l['rechnungsnr']}".lower())]
    unbekannt = [l for l in alle if l["lieferant"] == "Hersteller unbekannt"]
    warten = []
    try:
        wo = Path(settings()["eingang_ordner"]) / LS_ORDNER / "_Seriennummern offen"
        if wo.exists():
            warten = sorted(f.name for f in wo.iterdir() if f.is_file())
    except OSError:
        pass
    scan_wartend = len(list(SCAN_ORDNER.glob("*.jpg"))) if SCAN_ORDNER.exists() else 0
    return page(LS_SEITE, scan_wartend=scan_wartend, q=request.args.get("q", ""), hersteller=hersteller, hersteller_liste=hersteller_liste, liste=liste,
                unbekannt=unbekannt, warten=warten)


SCAN_SEITE = """
<div class=card><h2 style="margin-top:0">Dokument scannen</h2>
{% if seiten %}<p><b>{{seiten|length}} Seite{{'n' if seiten|length>1}}</b> gescannt. Weitere Seiten desselben Dokuments mit &bdquo;Weitere Seite scannen&ldquo;, danach &bdquo;Fertig &ndash; ablegen&ldquo;.</p>
<div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:12px">{% for n in seiten %}<a href="{{url_for('scan_bild',name=n)}}" target=_blank><img src="{{url_for('scan_bild',name=n,k=1)}}" style="height:170px;border:1px solid var(--line)"></a>{% endfor %}</div>
{% else %}<p>Noch keine Seite gescannt.</p>{% endif %}
<form method=post style="display:flex;gap:10px;flex-wrap:wrap">
 <button formaction="{{url_for('scan_start')}}">&#128424; {{'Weitere Seite scannen' if seiten else 'Seite scannen'}}</button>
 {% if seiten %}<button formaction="{{url_for('scan_fertig')}}">&#10003; Fertig &ndash; ablegen</button>
 <button class=sek formaction="{{url_for('scan_verwerfen')}}" onclick="return confirm('Gescannte Seiten wirklich verwerfen?')">Verwerfen</button>{% endif %}
 <a class="btn sek" href="{{url_for('lieferscheine_seite')}}">Zurück zu Lieferscheinen</a></form>
<p><small>Der Scandialog öffnet sich auf diesem Rechner. Das fertige Dokument landet im Eingangsordner und wird automatisch eingelesen (Lieferscheine werden erkannt, getrennt und nach Hersteller abgelegt).</small></p></div>"""

SCAN_ORDNER = DATA / "scan_aktuell"


@app.route("/scan")
def scan_seite():
    seiten = sorted(f.name for f in SCAN_ORDNER.glob("*.jpg")) if SCAN_ORDNER.exists() else []
    return page(SCAN_SEITE, seiten=seiten)


@app.route("/scan/bild/<name>")
def scan_bild(name):
    pfad = SCAN_ORDNER / secure_filename(name)
    if not pfad.exists():
        abort(404)
    if request.args.get("k"):  # Vorschau: verkleinert, damit riesige Scans sofort angezeigt werden
        buf = io.BytesIO()
        im = Image.open(pfad).convert("RGB")
        im.thumbnail((500, 700))
        im.save(buf, "JPEG", quality=80)
        buf.seek(0)
        return send_file(buf, mimetype="image/jpeg")
    return send_file(pfad)


@app.route("/scan/start", methods=["POST"])
def scan_start():
    """Oeffnet den Windows-Scandialog (WIA) und legt die gescannte Seite als JPEG ab."""
    import subprocess
    SCAN_ORDNER.mkdir(exist_ok=True)
    ziel = SCAN_ORDNER / f"seite_{datetime.now():%Y%m%d-%H%M%S}.jpg"
    try:
        p = subprocess.run(["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(BASE / "scan_wia.ps1"), str(ziel)],
                           capture_output=True, timeout=600, creationflags=0x08000000)
        neu = sorted(SCAN_ORDNER.glob(ziel.stem + "*.jpg"))
        if p.returncode == 0 and neu:
            flash(f"{len(neu)} Seite(n) gescannt." if len(neu) > 1 else "Seite gescannt.")
        elif p.returncode == 4:
            flash("Kein Papier im Einzug - Dokument einlegen und erneut scannen.")
        elif p.returncode == 3:
            flash("Scan abgebrochen.")
        else:
            flash("Scan fehlgeschlagen: " + (p.stderr.decode("utf-8", "replace").strip()[:200] or f"Code {p.returncode}"))
    except subprocess.TimeoutExpired:
        flash("Scan: Zeitüberschreitung (10 Minuten).")
    except OSError as e:
        flash(f"Scan nicht möglich: {e}")
    return redirect(url_for("scan_seite"))


@app.route("/scan/fertig", methods=["POST"])
def scan_fertig():
    """Alle gescannten Seiten zu EINEM PDF im Eingangsordner zusammenfassen (wird danach normal eingelesen)."""
    seiten = sorted(SCAN_ORDNER.glob("*.jpg")) if SCAN_ORDNER.exists() else []
    if not seiten:
        flash("Keine gescannten Seiten vorhanden.")
        return redirect(url_for("scan_seite"))
    bilder = []
    for f in seiten:
        im = Image.open(f).convert("RGB")
        if max(im.size) > 2400:  # Scan mit sehr hoher Aufloesung: auf ca. 200 dpi (A4) verkleinern, sonst werden die PDFs riesig
            im.thumbnail((2400, 2400))
        bilder.append(im)
    eingang = Path(settings()["eingang_ordner"])
    ziel = eingang / f"Scan_{datetime.now():%Y%m%d-%H%M%S}.pdf"
    tmp = ziel.with_suffix(".tmp")
    bilder[0].save(tmp, "PDF", save_all=True, append_images=bilder[1:], resolution=200.0, quality=85)
    tmp.replace(ziel)
    for f in seiten:
        f.unlink(missing_ok=True)
    flash(f"{len(seiten)} Seite(n) als {ziel.name} im Eingang abgelegt - wird in wenigen Sekunden eingelesen.")
    return redirect(url_for("lieferscheine_seite"))


@app.route("/scan/verwerfen", methods=["POST"])
def scan_verwerfen():
    for f in (SCAN_ORDNER.glob("*.jpg") if SCAN_ORDNER.exists() else []):
        f.unlink(missing_ok=True)
    flash("Gescannte Seiten verworfen.")
    return redirect(url_for("scan_seite"))


KASSE_SEITE = """
<style>@media print{.top,nav.band,.noprint{display:none!important}}</style>
<form method=get class="card noprint" style="display:flex;gap:12px;align-items:end;flex-wrap:wrap">
 <div><label>Kassentag</label><select name=tag onchange="this.form.submit()">
  {% for t in tage %}<option value="{{t}}" {{'selected' if t==tag}}>{{t[8:]}}.{{t[5:7]}}.{{t[:4]}}{{' (neuestes)' if loop.first}}</option>{% endfor %}</select></div>
 <button type=submit formmethod=post formaction="{{url_for('aktualisieren')}}" name=zurueck value="{{request.full_path.rstrip('?')}}" class="sek noprint">&#8635; Aktualisieren</button>
 <button type=button class=sek onclick="window.print()">Drucken</button></form>
{% if aktuell %}<div class=card id=bestand><button type=button class="sek noprint" style="float:right" onclick="druckBestand()">Kassenbestand drucken</button><div style="font-size:13px;color:var(--muted,#666)">Aktueller Kassenbestand &ndash; Stand {{aktuell.datum[8:]}}.{{aktuell.datum[5:7]}}.{{aktuell.datum[:4]}}</div>
<div style="font-size:30px;font-weight:700">{{'{:,.2f}'.format(aktuell.bestand).replace(',','X').replace('.',',').replace('X','.')}} &euro;</div></div>{% endif %}
{% if liste %}<details class="card" id=tagesliste open><summary><b>Tagesums&auml;tze Kasse</b> ({{liste|length}} Tage)</summary>
<table style="max-width:760px"><tr><th>Datum</th><th class=r>Bar</th><th class=r>Karte (EC)</th><th class=r>Gesamt</th><th class=r>Kassenbestand</th></tr>
{% for t in liste %}<tr><td><a href="{{url_for('kasse_seite',tag=t.datum)}}">{{t.datum[8:]}}.{{t.datum[5:7]}}.{{t.datum[:4]}}</a></td>
<td class=r>{{'%.2f'|format(t.bar)|replace('.',',')}}</td><td class=r>{{'%.2f'|format(t.karte)|replace('.',',')}}</td>
<td class=r><b>{{'%.2f'|format(t.gesamt)|replace('.',',')}}</b></td><td class=r>{{'%.2f'|format(t.bestand)|replace('.',',') if t.bestand is not none}}</td></tr>{% endfor %}
<tr><td><b>Summe</b></td><td class=r><b>{{'%.2f'|format(liste|sum(attribute='bar'))|replace('.',',')}}</b></td><td class=r><b>{{'%.2f'|format(liste|sum(attribute='karte'))|replace('.',',')}}</b></td><td class=r><b>{{'%.2f'|format(liste|sum(attribute='gesamt'))|replace('.',',')}}</b></td><td></td></tr></table></details>{% endif %}
{% if aktuell %}<details class="card noprint" id=kassensturz open><summary><b>Kassensturz</b> &ndash; Bargeld z&auml;hlen und mit dem Kassenbestand abgleichen</summary>
<style>.stz{border-collapse:collapse;width:auto!important;max-width:460px}.stz td,.stz th{padding:3px 8px;vertical-align:middle}.stz input{width:90px;text-align:right}
.nur-druck{display:none}
@media print{#tagesliste td,#tagesliste th{padding:2px 8px!important;font-size:11px}#tagesliste a{color:#000;text-decoration:none}}
@media print{.druckweg{display:none!important}body.nur-sturz #kassensturz{display:block!important;border:0;box-shadow:none;padding:0}
body.nur-sturz .nicht-druck,body.nur-sturz #stz img{display:none!important}body.nur-sturz #stz td:first-child{width:0!important}
body.nur-sturz #kassensturz .nur-druck{display:block}body.nur-sturz #stz{width:100%!important;max-width:560px}
body.nur-sturz #stz td,body.nur-sturz #stz th{padding:5px 8px;border-bottom:1px solid #bbb}
body.nur-sturz #stz input{border:0;background:none;-moz-appearance:textfield;appearance:textfield}
body.nur-sturz input::-webkit-inner-spin-button{-webkit-appearance:none}
body.nur-sturz.leer .bt,body.nur-sturz.leer #sm,body.nur-sturz.leer #df{visibility:hidden}}
</style>
<form method=post action="{{url_for('kassensturz_speichern')}}"><table class=stz id=stz><tr><th></th><th>Wert</th><th class=r>Anzahl</th><th class=r>Betrag</th></tr>
{% for cent,name,art,farbe in sturz_werte %}<tr>
<td style="text-align:center;width:100px"><img src="{{url_for('geld_bild',name=bild_namen[cent])}}" alt="{{name|safe}}" style="height:{{'46px' if art=='s' else '34px'}};max-width:90px;{{'width:'~(26+(cent if cent<=50 else 0)*0.4)~'px;height:auto' if art=='m' and cent<=50 else ''}}"></td>
<td>{{name|safe}}</td><td class=r><input type=number min=0 step=1 name="n{{cent}}" data-c="{{cent}}" value="" inputmode=numeric></td><td class=r><span class=bt>0,00</span> &euro;</td></tr>{% endfor %}
<tr><td></td><td colspan=2><b>Gez&auml;hlt</b></td><td class=r><b><span id=sm>0,00</span> &euro;</b></td></tr>
<tr><td></td><td colspan=2>Kassenbestand laut Kasse ({{aktuell.datum[8:]}}.{{aktuell.datum[5:7]}}.)</td><td class=r><span id=soll data-v="{{'%.2f'|format(aktuell.bestand)}}">{{'%.2f'|format(aktuell.bestand)|replace('.',',')}}</span> &euro;</td></tr>
<tr><td></td><td colspan=2><b>Differenz</b></td><td class=r><b><span id=df>0,00</span> &euro;</b></td></tr></table>
<div class=nur-druck style="margin:28px 0 0"><p>Notiz: <span id=dnotiz></span></p>
<p style="margin-top:40px">Gezählt am <span id=dzeit></span> &nbsp;&nbsp;&nbsp; Unterschrift: ______________________________</p></div>
<p class=nicht-druck style="display:flex;gap:10px;align-items:center;flex-wrap:wrap"><input name=notiz placeholder="Notiz (optional)" style="flex:1;min-width:200px"><button type=submit>Kassensturz speichern</button><button type=button class=sek onclick="document.querySelectorAll('#stz input[data-c]').forEach(i=>i.value='');rechne()">Leeren</button><button type=button class=sek onclick="druckSturz()">Kassensturz drucken</button></p></form>
<script>
function eur(x){return x.toFixed(2).replace('.',',')}
function rechne(){let s=0;document.querySelectorAll('#stz input[data-c]').forEach(i=>{const v=parseInt(i.value||0)||0;const b=v*parseInt(i.dataset.c)/100;i.closest('tr').querySelector('.bt').textContent=eur(b);s+=b});
document.getElementById('sm').textContent=eur(s);const d=s-parseFloat(document.getElementById('soll').dataset.v);const e=document.getElementById('df');e.textContent=(d>0.004?'+':'')+eur(Math.abs(d)<0.005?0:d);e.parentNode.style.color=Math.abs(d)<0.005?'#15803d':'#b91c1c'}
document.querySelectorAll('#stz input[data-c]').forEach(i=>i.addEventListener('input',rechne));rechne();
function druckSturz(){const k=document.getElementById('kassensturz');k.open=true;
for(let e=k;e&&e!==document.body;e=e.parentNode){for(const c of e.parentNode.children){if(c!==e&&c.tagName!=='SCRIPT'&&c.tagName!=='STYLE')c.classList.add('druckweg')}}
const leer=![...document.querySelectorAll('#stz input[data-c]')].some(i=>i.value);
document.body.classList.add('nur-sturz');document.body.classList.toggle('leer',leer);
document.getElementById('dnotiz').textContent=k.querySelector('input[name=notiz]').value;
document.getElementById('dzeit').textContent=leer?'______________':new Date().toLocaleString('de-DE',{dateStyle:'medium',timeStyle:'short'});
window.print()}
function druckBestand(){const ziel=['bestand','tagesliste'].map(i=>document.getElementById(i)).filter(Boolean);
const t=document.getElementById('tagesliste');if(t)t.open=true;
for(const k of ziel){for(let e=k;e&&e!==document.body;e=e.parentNode){for(const c of e.parentNode.children){if(!ziel.some(z=>c===z||c.contains(z))&&c.tagName!=='SCRIPT'&&c.tagName!=='STYLE')c.classList.add('druckweg')}}}
window.print()}
window.addEventListener('afterprint',()=>{document.body.classList.remove('nur-sturz','leer');document.querySelectorAll('.druckweg').forEach(c=>c.classList.remove('druckweg'))});
</script>
{% if stuerze %}<div class=nicht-druck><h4 style="margin:14px 0 4px">Letzte Kassenst&uuml;rze</h4><table style="max-width:700px"><tr><th>Zeit</th><th class=r>Gez&auml;hlt</th><th class=r>Soll</th><th class=r>Differenz</th><th>Notiz</th></tr>
{% for z in stuerze %}<tr><td>{{z.zeit[8:10]}}.{{z.zeit[5:7]}}.{{z.zeit[:4]}} {{z.zeit[11:16]}}</td><td class=r>{{'%.2f'|format(z.summe)|replace('.',',')}}</td><td class=r>{{'%.2f'|format(z.soll)|replace('.',',') if z.soll is not none}}</td>
<td class=r {{'style="color:#b91c1c;font-weight:700"'|safe if z.soll is not none and (z.summe-z.soll)|abs>0.004}}>{{'%+.2f'|format(z.summe-z.soll)|replace('.',',') if z.soll is not none}}</td><td>{{z.notiz}}</td></tr>{% endfor %}</table></div>{% endif %}
</details>{% endif %}
{% if not tag %}<div class=card>Noch kein Kassenbuch vorhanden. Lege die Kassenbuch-PDFs in den Eingangsordner.</div>{% else %}
<div class=card><h2 style="margin-top:0">Kassenbuch {{tag[8:]}}.{{tag[5:7]}}.{{tag[:4]}}</h2>
<table style="max-width:760px"><tr>{% for z in summen %}<th class=r>{{z.art}}</th>{% endfor %}<th class=r>Gesamt</th></tr>
<tr>{% for z in summen %}<td class=r><b>{{'%.2f'|format(z.summe)|replace('.',',')}}</b> <small>({{z.n}})</small></td>{% endfor %}<td class=r><b>{{'%.2f'|format(gesamt)|replace('.',',')}}</b></td></tr></table>
</div>
<div class=card><table><tr><th>Zeit</th><th>Beleg</th><th>Kunde</th><th>Rechnung</th><th>Zahlart</th><th class=r>Betrag</th><th>Status der Rechnung</th></tr>
{% for z in zeilen %}<tr><td>{{z.zeit}}</td><td>{{z.beleg}}</td><td>{{z.name}}</td><td>{{z.rechnungsnr}}</td><td>{{z.zahlart}}</td>
<td class=r>{{'%.2f'|format(z.betrag)|replace('.',',')}}</td>
<td class="z-{{z.status or 'offen'}}">{% if z.rechnungsnr %}{{z.status or 'nicht in der App'}}{% endif %}</td></tr>
{% else %}<tr><td colspan=7>Keine Buchungszeilen in diesem Kassenbuch gefunden.</td></tr>{% endfor %}</table></div>
{% for d in dokumente %}<details class="card noprint" open><summary><b>{{d.notiz}}</b> &ndash; <a href="{{url_for('beleg',rid=d.id)}}" target=_blank>PDF in neuem Fenster</a></summary>
<iframe src="{{url_for('beleg',rid=d.id)}}" style="width:100%;height:820px;border:1px solid var(--line);margin-top:8px"></iframe></details>{% endfor %}
{% endif %}"""


def kasse_tagesliste():
    """Je Kassentag: Bar, Karte (EC/Credit), Scheck und Kassenbestand (neuester zuerst)."""
    tage = {}
    for r in db().execute("SELECT datum, COALESCE(zahlart,'Bar') za, SUM(betrag) s FROM kassenzeilen GROUP BY datum, za"):
        t = tage.setdefault(r["datum"], dict(datum=r["datum"], bar=0.0, karte=0.0, scheck=0.0, bestand=None))
        k = "karte" if r["za"] == "Karte" else "scheck" if r["za"] == "Scheck" else "bar"
        t[k] += r["s"] or 0
    for r in db().execute("SELECT datum, bar, credit, scheck, bestand FROM kassentage ORDER BY dokument_id"):
        t = tage.setdefault(r["datum"], dict(datum=r["datum"], bar=0.0, karte=0.0, scheck=0.0, bestand=None))
        t["bar"] += r["bar"] or 0
        t["karte"] += r["credit"] or 0
        t["scheck"] += r["scheck"] or 0
        if r["bestand"] is not None:  # bei mehreren Ausdrucken zaehlt der zuletzt eingelesene
            t["bestand"] = r["bestand"]
    out = sorted(tage.values(), key=lambda t: t["datum"], reverse=True)
    for t in out:
        t["gesamt"] = t["bar"] + t["karte"] + t["scheck"]
    return out


STURZ_WERTE = [  # (Wert in Cent, Bezeichnung, Art, Farbe)
    (1, "1 Cent", "m", "#b87333"), (2, "2 Cent", "m", "#b87333"), (5, "5 Cent", "m", "#b87333"),
    (10, "10 Cent", "m", "#d4af37"), (20, "20 Cent", "m", "#d4af37"), (50, "50 Cent", "m", "#d4af37"),
    (100, "1 &euro;", "m2", "#c9c9c9"), (200, "2 &euro;", "m2", "#c9c9c9"),
    (500, "5 &euro;", "s", "#9ca3a1"), (1000, "10 &euro;", "s", "#e0707a"), (2000, "20 &euro;", "s", "#5f8fd6"),
    (5000, "50 &euro;", "s", "#e8964a"), (10000, "100 &euro;", "s", "#6cb36c"), (20000, "200 &euro;", "s", "#d9b84a")]


GELD_ORDNER = BASE / "geld"
BILD_NAMEN = {1: "c1.gif", 2: "c2.gif", 5: "c5.gif", 10: "c10.gif", 20: "c20.gif", 50: "c50.gif", 100: "c100.gif", 200: "c200.png",
              500: "n5.png", 1000: "n10.png", 2000: "n20.jpg", 5000: "n50.png", 10000: "n100.jpg", 20000: "n200.jpg"}


@app.route("/geld/<name>")
def geld_bild(name):
    pfad = GELD_ORDNER / secure_filename(name)
    if not pfad.exists():
        abort(404)
    return send_file(pfad, max_age=86400)


@app.route("/kasse/sturz", methods=["POST"])
def kassensturz_speichern():
    zahlungen_synchronisieren()  # aktuellsten Kassenbestand einlesen
    zaehlung = {}
    for cent, _, _, _ in STURZ_WERTE:
        try:
            n = max(0, int(request.form.get(f"n{cent}") or 0))
        except ValueError:
            n = 0
        if n:
            zaehlung[str(cent)] = n
    summe = sum(int(k) * v for k, v in zaehlung.items()) / 100
    liste = kasse_tagesliste()
    ak = next((t for t in liste if t["bestand"] is not None), None)
    db().execute("INSERT INTO kassensturz(zeit,zaehlung,summe,soll,soll_stand,notiz) VALUES(?,?,?,?,?,?)",
                 (datetime.now().isoformat(timespec="seconds"), json.dumps(zaehlung), summe, ak["bestand"] if ak else None,
                  ak["datum"] if ak else None, (request.form.get("notiz") or "").strip()))
    db().commit()
    flash(f"Kassensturz gespeichert: gezählt {summe:.2f} €".replace(".", ",", 1))
    return redirect(url_for("kasse_seite") + "#kassensturz")


@app.route("/kasse")
def kasse_seite():
    zahlungen_synchronisieren()
    tage = [r[0] for r in db().execute("SELECT DISTINCT datum FROM kassentage ORDER BY datum DESC")]
    tag = request.args.get("tag") if request.args.get("tag") in tage else (tage[0] if tage else "")
    dokumente, zeilen, tagesjournal = [], [], None
    if tag:
        dokumente = [dict(r) for r in db().execute(
            "SELECT id, notiz FROM rechnungen WHERE id IN (SELECT dokument_id FROM kassentage WHERE datum=?) ORDER BY notiz, id", (tag,))]
        status = {r[0]: r[1] for r in db().execute("SELECT rechnungsnr, zahlung FROM rechnungen WHERE rechnungsnr<>'' AND belegart IN (?,?)", AUSGANG_RECHNUNGEN[:2])}
        zeilen = [dict(r, status=status.get(r["rechnungsnr"])) for r in db().execute(
            "SELECT * FROM kassenzeilen WHERE datum=? ORDER BY zeit, beleg", (tag,))]
        tj = db().execute("SELECT SUM(credit) credit, SUM(bar) bar, SUM(scheck) scheck FROM kassentage WHERE datum=?", (tag,)).fetchone()
        tagesjournal = dict(tj)
    summen = []
    for art in ZAHLARTEN:
        sel = [z for z in zeilen if (z["zahlart"] or "Bar") == art]
        if sel:
            summen.append(dict(art=art, n=len(sel), summe=sum(z["betrag"] for z in sel)))
    stuerze = [dict(r) for r in db().execute("SELECT * FROM kassensturz ORDER BY id DESC LIMIT 8")]
    liste = kasse_tagesliste()
    aktuell = next((t for t in liste if t["bestand"] is not None), None)
    return page(KASSE_SEITE, bild_namen=BILD_NAMEN, stuerze=stuerze, sturz_werte=STURZ_WERTE, liste=liste, aktuell=aktuell, tage=tage, tag=tag, dokumente=dokumente, zeilen=zeilen, summen=summen, tagesjournal=tagesjournal,
                gesamt=sum(z["betrag"] for z in zeilen))


OP_SEITE = """
<style>details.bank{background:#fff;border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:6px;margin-bottom:10px;padding:0 18px}details.bank>summary{cursor:pointer;font:600 14px Tahoma,Arial,sans-serif;color:var(--head);padding:9px 0}details.bank[open]{padding-bottom:14px}details.bank[open]>summary{border-bottom:1px solid var(--line);margin-bottom:10px}
@media print{.top,nav.band,.noprint{display:none!important}}</style>
<form method=get class="card noprint" style="display:flex;gap:12px;align-items:end;flex-wrap:wrap">
 <div><label>Rechnungskreis</label><select name=kreis onchange="this.form.submit()"><option value="">alle</option>
  <option value=261 {{'selected' if kreis=='261'}}>261 Verkauf</option><option value=263 {{'selected' if kreis=='263'}}>263 Service</option></select></div>
 <div style="flex:1"><label>Suche (Kunde oder Rechnungsnummer)</label><input name=q value="{{q}}"></div>
 <button>Filtern</button> <a class="btn sek" href="{{url_for('op_seite')}}">Zurücksetzen</a>
 <button type=submit formmethod=post formaction="{{url_for('aktualisieren')}}" name=zurueck value="{{request.full_path.rstrip('?')}}" class="sek noprint">&#8635; Aktualisieren</button>
 <button type=button class=sek onclick="window.print()">Drucken</button></form>
{% if erinnerung %}<details class=bank id=erinnerung open style="border-left-color:#b45309"><summary style="color:#b45309">Erinnerung: länger als {{tage}} Tage offen ({{erinnerung|length}}) &ndash; {{'%.2f'|format(erinnerung|sum(attribute='rest'))|replace('.',',')}} &euro;</summary>
<table><tr><th>Rechnungsdatum</th><th class=r>Tage offen</th><th>Rg.-Nr.</th><th>Kunde</th><th class=r>Rechnung</th><th class=r>noch offen</th><th class=noprint></th></tr>
{% for r in erinnerung %}<tr><td>{{r.datum[8:]}}.{{r.datum[5:7]}}.{{r.datum[:4]}}</td><td class=r {{'style="color:#b91c1c;font-weight:700"'|safe if r.tage>30}}>{{r.tage}}</td><td>{{r.rechnungsnr}}</td><td>{{r.name}}</td>
<td class=r>{{'%.2f'|format(r.brutto)|replace('.',',')}}</td><td class=r><b>{{'%.2f'|format(r.rest)|replace('.',',')}}</b>{% if r.bezahlt %}<br><small>{{'%.2f'|format(r.bezahlt)|replace('.',',')}} bezahlt</small>{% endif %}</td>
<td class=noprint><a href="{{url_for('bearbeiten',rid=r.id)}}">prüfen</a></td></tr>{% endfor %}</table></details>{% endif %}
<details class=bank open><summary>Offene-Posten-Liste Ausgangsrechnungen &ndash; Stand {{heute}} ({{liste|length}} Posten, {{'%.2f'|format(summe)|replace('.',',')}} &euro; offen)</summary>
<table><tr><th>Kd.-Nr.</th><th>Name</th><th>Rg.-Nr.</th><th>Rg.-Datum</th><th class=r>Rg.-Betrag</th><th class=r>off.-Betrag</th><th class=r>Tage</th><th class=noprint></th></tr>
{% for r in liste %}<tr><td>{{r.kd}}</td><td>{{r.name}}</td><td>{{r.rechnungsnr}}</td><td>{{r.datum[8:]}}.{{r.datum[5:7]}}.{{r.datum[:4]}}</td>
<td class=r>{{'%.2f'|format(r.brutto)|replace('.',',')}}</td><td class=r><b>{{'%.2f'|format(r.rest)|replace('.',',')}}</b></td>
<td class=r {{'style="color:#b91c1c"'|safe if r.tage>tage}}>{{r.tage}}</td><td class=noprint><a href="{{url_for('bearbeiten',rid=r.id)}}">öffnen</a></td></tr>
{% else %}<tr><td colspan=8 style="color:#047857"><b>&#10003; Keine offenen Posten.</b></td></tr>{% endfor %}
<tr><th colspan=4 class=r>Summe</th><th class=r>{{'%.2f'|format(liste|sum(attribute='brutto'))|replace('.',',')}}</th><th class=r>{{'%.2f'|format(summe)|replace('.',',')}}</th><th colspan=2></th></tr></table>
<small>Offen = Rechnungsbetrag minus Zahlungen aus Kassenbuch und Kontoauszug (inkl. von Hand bestätigter Zahlungen).</small></details>"""


def kundennr_aus_beleg(datei):
    """Kundennummer aus der Ausgangsrechnung selbst ('Kd.-Nr.' im Kopf, erster Wert nach der Beschriftungszeile 'Seite-Nr.:')."""
    if not datei or not str(datei).lower().endswith(".pdf"):
        return ""
    pfad = BELEGE / datei
    if not pfad.exists():
        return ""
    zeilen = [z.strip() for z in pdf_text(pfad, max_seiten=1).split("\n")]
    for i, z in enumerate(zeilen):
        if z.startswith("Seite-Nr"):
            for y in zeilen[i + 1:i + 12]:
                if re.fullmatch(r"\d{2,6}", y):
                    return y
    return ""


@app.route("/op")
def op_seite():
    zahlungen_synchronisieren()
    kreis = request.args.get("kreis", "")
    q = request.args.get("q", "").strip().lower()
    try:
        tage = int(settings().get("erinnerung_tage") or 14)
    except ValueError:
        tage = 14
    eintraege, _ = liste_waehlen(listen_laden(), "alle")
    pay = zahlungsstand()
    liste = []
    for r in db().execute("SELECT id, datum, lieferant, rechnungsnr, brutto, datei FROM rechnungen WHERE belegart IN (?,?) AND rechnungsnr<>'' "
                          "AND COALESCE(zahlung,'offen')<>'bezahlt' AND ABS(COALESCE(brutto,0))>0.004 ORDER BY rechnungsnr", AUSGANG_RECHNUNGEN[:2]):
        bezahlt = (pay.get(r["rechnungsnr"]) or {}).get("summe", 0)
        rest = round(abs(r["brutto"]) - bezahlt, 2)
        e = eintraege.get(r["rechnungsnr"]) or {}
        if rest <= 0.01 or (kreis and not r["rechnungsnr"].startswith(kreis)):
            continue
        if q and q not in f"{r['lieferant']} {r['rechnungsnr']}".lower():
            continue
        liste.append(dict(r, name=r["lieferant"], kd=kundennr_aus_beleg(r["datei"]) or e.get("kd", ""), brutto=abs(r["brutto"]), rest=rest, bezahlt=bezahlt,
                          tage=(date.today() - date.fromisoformat(r["datum"])).days))
    erinnerung = sorted((dict(r) for r in liste if r["tage"] > tage), key=lambda r: -r["tage"])
    return page(OP_SEITE, liste=liste, summe=sum(r["rest"] for r in liste), erinnerung=erinnerung, tage=tage, kreis=kreis, q=request.args.get("q", ""),
                heute=date.today().strftime("%d.%m.%Y"))


def pruefliste():
    """Belege, bei denen etwas nicht stimmen kann (falsch eingeordnet, Betrag/Nummer fehlt) - werden auf der Uebersicht gemeldet."""
    start = settings()["start_datum"]
    out = []
    quitt = {r[0] for r in db().execute("SELECT rechnungsnr FROM quittiert")}  # als 0,00 bestaetigt = in Ordnung
    for r in db().execute("SELECT id, datum, lieferant, belegart, rechnungsnr, brutto, zahlung, zu_rechnung FROM rechnungen "
                          "WHERE datei IS NOT NULL AND (datum>=? OR COALESCE(zahlung,'offen')<>'bezahlt') "
                          "AND belegart NOT IN ('Kassenbuch','Rechnungsausgangliste','Monatsjournal Kasse','Primanota') ORDER BY datum DESC, id DESC",
                          (start,)):
        probleme = []
        if r["belegart"] == UNKLAR:
            probleme.append("nicht zugeordnet (Belegart/Lieferant unbekannt)")
        if (r["lieferant"] or "").startswith("Joachim Bl"):
            probleme.append("eigene Firma als Lieferant/Kunde - vermutlich falsch eingeordnet")
        if r["belegart"] in ("Rechnungsausgang Service", "Rechnungsausgang Verkauf") and not re.fullmatch(
                r"26[13]\d{4}(/\d)?", r["rechnungsnr"] or ""):  # '/1' = Stornorechnung
            probleme.append("Ausgangsrechnung ohne eigene Nummer (261xxxx/263xxxx) - evtl. Eingangsrechnung?")
        if r["belegart"] == BESTELLUEBERSICHT and not r["zu_rechnung"]:
            probleme.append("keine passende Ausgangsrechnung (Name + Gesamtbetrag brutto) gefunden - bitte zuordnen")
        if r["belegart"] == EINGANG:
            if not r["brutto"] and (r["rechnungsnr"] or "") not in quitt:
                probleme.append("Betrag fehlt (0,00 €)")
            if not (r["rechnungsnr"] or "").strip():
                probleme.append("Rechnungsnummer fehlt")
        if probleme:
            out.append(dict(r, probleme=probleme))
    return out


@app.route("/")
def index():
    zahlungen_synchronisieren()  # Zahlstatus immer aktuell (wie Bank/Abgleich/Zahlungen)
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    zahlung = request.args.get("zahlung", "")
    zahlart = request.args.get("zahlart", "")
    monat = request.args.get("monat", "")
    belegart = request.args.get("belegart", "")
    sql, par = "SELECT * FROM rechnungen WHERE 1=1", []
    if belegart != "Primanota":  # Primanota gehoert nur zu den Kassenbuch-Unterlagen (Monatspaket), nicht in die Liste
        sql += " AND belegart<>'Primanota'"
    if q:
        sql += " AND (lieferant LIKE ? OR rechnungsnr LIKE ? OR notiz LIKE ?)"
        par += [f"%{q}%"] * 3
    if status:
        sql += " AND status=?"
        par.append(status)
    if zahlart:
        sql += " AND COALESCE(zahl_art,'') LIKE ?"
        par.append(f"%{zahlart}%")
    if zahlung == "unbezahlt":  # nur Rechnungen, die noch nicht (voll) bezahlt sind
        sql += " AND COALESCE(zahlung,'offen')<>'bezahlt' AND belegart IN (" + ",".join("?" * len(RECHNUNGSARTEN)) + ")"
        par += list(RECHNUNGSARTEN)
    elif zahlung:
        sql += " AND COALESCE(zahlung,'offen')=? AND belegart IN (" + ",".join("?" * len(RECHNUNGSARTEN)) + ")"
        par += [zahlung] + list(RECHNUNGSARTEN)
    if monat:
        sql += " AND substr(datum,1,7)=?"
        par.append(monat)
    if belegart:
        sql += " AND belegart=?"
        par.append(belegart)
    rows = []
    for r in db().execute(sql + " ORDER BY datum DESC, id DESC", par):
        d = dict(r)
        d["netto"] = netto(r["brutto"], r["mwst_satz"])
        rows.append(type("R", (), d))
    summen = {}
    for r in rows:
        z = summen.setdefault(r.belegart, dict(art=r.belegart, n=0, netto=0.0, brutto=0.0))
        z["n"] += 1
        z["netto"] += r.netto
        z["brutto"] += r.brutto
    doppelte = []
    for g in db().execute("SELECT hash FROM rechnungen WHERE hash IS NOT NULL GROUP BY hash HAVING COUNT(*)>1"):
        doppelte.append(db().execute("SELECT id, rechnungsnr, lieferant, datum, notiz FROM rechnungen WHERE hash=? "
                                     "ORDER BY id", (g["hash"],)).fetchall())
    # gleiche Rechnung als zweites PDF (anderer Dateiinhalt, z. B. erneut gedruckt/gescannt): Belegart + Nummer + Betrag
    marks = ",".join("?" * len(RECHNUNGSARTEN))
    for g in db().execute("SELECT belegart, rechnungsnr, ROUND(brutto,2) b FROM rechnungen WHERE rechnungsnr<>'' AND datei IS NOT NULL "
                          f"AND belegart IN ({marks}) GROUP BY belegart, rechnungsnr, ROUND(brutto,2) HAVING COUNT(*)>1",
                          RECHNUNGSARTEN):
        gruppe = db().execute("SELECT id, rechnungsnr, lieferant, datum, notiz FROM rechnungen WHERE belegart=? AND rechnungsnr=? "
                              "AND ROUND(brutto,2)=? ORDER BY id", (g["belegart"], g["rechnungsnr"], g["b"])).fetchall()
        if not any({r["id"] for r in gruppe} <= {x["id"] for x in alt} for alt in doppelte):
            doppelte.append(gruppe)
    return page(INDEX, pruefen=pruefliste(), erinnerung=ausgang_ueberfaellig(), skonto_n=len(skonto_offen()), skonto_dringend=sum(1 for x in skonto_offen() if x["rest"] <= 3),
                heute=date.today().isoformat(), settings_tage=settings().get("erinnerung_tage") or 14, lastschrift_lief=lieferanten_lastschrift(settings()), doppelte=doppelte, summen=list(summen.values()), rows=rows, q=q, status=status, zahlung=zahlung, zahlart=zahlart, ZAHLARTEN=ZAHLARTEN, STATUS=STATUS, ZAHLUNG=ZAHLUNG, RECHNUNGSARTEN=RECHNUNGSARTEN, monat=monat,
                belegart=belegart, BELEGARTEN=BELEGARTEN_ALLE, UNKLAR=UNKLAR,
                ordner=settings()["eingang_ordner"], ausg_fehlt=len(fehlende_ausgangsrechnungen()[0]),
                unklar=db().execute("SELECT COUNT(*) FROM rechnungen WHERE belegart=?", (UNKLAR,)).fetchone()[0],
                sb=sum(r.brutto for r in rows), sn=sum(r.netto for r in rows))


def belegart_ist_eingang(art):
    return (art or EINGANG) == EINGANG


def _speichern(rid=None):
    f = request.form
    try:
        b = f["brutto"].strip()
        brutto = 0.0 if not b else (float(b.replace(".", "").replace(",", ".")) if "," in b else float(b))
    except ValueError:
        flash("Bruttobetrag ungültig.")
        return None
    kat = f["kategorie"] if f["kategorie"] in KATEGORIEN else "Sonstiges"
    konto = f.get("konto", "").strip() or KATEGORIEN[kat]
    name_neu = f["lieferant"].strip()
    if f.get("lief_neu") and name_neu and belegart_ist_eingang(f.get("belegart")):  # neuen Lieferanten in die Liste aufnehmen
        cfg = settings()
        if name_neu in lieferanten_liste(cfg):
            flash(f"Lieferant „{name_neu}“ gibt es schon - zugeordnet.")
        else:
            alias = f.get("lief_alias", "").strip()
            zeile = name_neu + (f" | {alias}" if alias and alias != name_neu else "") + (f" = {kat}" if kat != "Sonstiges" else "")
            zusatz = ((cfg.get("lieferanten_zusatz") or "").strip() + "\n" + zeile).strip()
            db().execute("INSERT OR REPLACE INTO settings(k,v) VALUES('lieferanten_zusatz',?)", (zusatz,))
            flash(f"Neuer Lieferant angelegt: {zeile}")
    datei_name = dh = None
    up = request.files.get("datei")
    if up and up.filename:
        ext = Path(up.filename).suffix.lower()
        if ext not in ERLAUBT:
            flash("Dateityp nicht erlaubt (PDF, JPG, PNG, TIF).")
            return None
        daten = up.read()
        dh = hashlib.sha1(daten).hexdigest()
        dup = db().execute("SELECT rechnungsnr, lieferant, datum FROM rechnungen WHERE hash=? AND id<>?",
                           (dh, rid or -1)).fetchone()
        if dup:
            flash(f"Diese Datei ist bereits abgelegt ({dup['rechnungsnr'] or dup['lieferant']} vom {dup['datum']}) "
                  "- nicht doppelt gespeichert.")
            return None
        datei_name = f"{uuid.uuid4().hex}{ext}"
        (BELEGE / datei_name).write_bytes(daten)
    belegart = f.get("belegart") if f.get("belegart") in BELEGARTEN_ALLE else EINGANG
    vals = (f["datum"], f["lieferant"].strip(), f["rechnungsnr"].strip(), brutto,
            float(f["mwst_satz"]), kat, konto, f["status"], f["notiz"].strip())
    if rid is None:
        db().execute("INSERT INTO rechnungen(datum,lieferant,rechnungsnr,brutto,mwst_satz,kategorie,"
                     "konto,status,notiz,datei,guid,angelegt,belegart) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     vals + (datei_name, str(uuid.uuid4()), datetime.now().isoformat(timespec="seconds"), belegart))
    else:
        db().execute("UPDATE rechnungen SET datum=?,lieferant=?,rechnungsnr=?,brutto=?,mwst_satz=?,"
                     "kategorie=?,konto=?,status=?,notiz=?,belegart=?,skonto_v2=NULL WHERE id=?", vals + (belegart, rid))
        if datei_name:
            alt = lade(rid)["datei"]
            db().execute("UPDATE rechnungen SET datei=? WHERE id=?", (datei_name, rid))
            if alt:
                (BELEGE / alt).unlink(missing_ok=True)
    ziel_id = rid if rid is not None else db().execute("SELECT MAX(id) FROM rechnungen").fetchone()[0]
    if dh:
        db().execute("UPDATE rechnungen SET hash=? WHERE id=?", (dh, ziel_id))
    db().commit()
    zahlungen_synchronisieren()  # geaendertes/neues Dokument: Zahlstatus und Abgleich ueberall neu rechnen
    return True


@app.route("/neu", methods=["GET", "POST"])
def neu():
    if request.method == "POST" and _speichern():
        flash("Rechnung gespeichert.")
        return redirect(url_for("index"))
    r = type("R", (), dict(id=None, datum=date.today().isoformat(), lieferant="", rechnungsnr="",
                           brutto=0, mwst_satz=19, kategorie="Sonstiges", konto="",
                           status=STATUS[0], zahlung="offen", notiz="", datei=None, belegart=EINGANG))
    return page(FORM, r=r, KAT=KATEGORIEN, STATUS=STATUS, ZAHLUNG=ZAHLUNG, BELEGARTEN=BELEGARTEN_ALLE,
                LIEFERANTEN=lieferanten_liste(settings()), AUSWAHL=[], LIEFERSCHEINE=[])


@app.route("/<int:rid>/bearbeiten", methods=["GET", "POST"])
def bearbeiten(rid):
    r = lade(rid)
    if request.method == "POST" and _speichern(rid):
        if "zu_rechnung" in request.form:
            db().execute("UPDATE rechnungen SET zu_rechnung=? WHERE id=?", (request.form["zu_rechnung"].strip(), rid))
            db().commit()
        flash("Änderungen gespeichert.")
        return redirect(url_for("index"))
    auswahl, lieferscheine = [], []
    if r["belegart"] == BESTELLUEBERSICHT:  # Ausgangsrechnungen zur Auswahl: gleicher Betrag und Name zuerst
        bn = _norm(r["lieferant"] or "")
        alle = db().execute("SELECT rechnungsnr, lieferant, brutto, datum FROM rechnungen WHERE belegart IN (?,?) AND rechnungsnr<>'' "
                            "AND datum>=? ORDER BY datum DESC", AUSGANG_RECHNUNGEN[:2] + ((date.today() - timedelta(days=150)).isoformat(),)).fetchall()
        auswahl = sorted(alle, key=lambda x: (0 if abs(abs(x["brutto"] or 0) - abs(r["brutto"] or 0)) < 0.005 else 1,
                                              0 if _norm(x["lieferant"] or "") and (_norm(x["lieferant"] or "") in bn or bn in _norm(x["lieferant"] or "")) else 1))
    elif r["belegart"] == "Lieferschein":  # Rechnungen zur Auswahl: gleicher Hersteller zuerst, dann die uebrigen (letzte 150 Tage)
        alle = db().execute("SELECT rechnungsnr, lieferant, brutto, datum FROM rechnungen WHERE belegart=? AND rechnungsnr<>'' "
                            "AND datum>=? ORDER BY datum DESC", (EINGANG, (date.today() - timedelta(days=150)).isoformat())).fetchall()
        kern = (r["lieferant"] or "").split()[0].lower() if r["lieferant"] else ""
        auswahl = sorted(alle, key=lambda x: 0 if kern and (x["lieferant"] or "").lower().startswith(kern) else 1)
    elif r["rechnungsnr"]:
        lieferscheine = db().execute("SELECT id, belegart, rechnungsnr, lieferant, datum FROM rechnungen "
                                     "WHERE belegart IN ('Lieferschein', ?) AND zu_rechnung=? ORDER BY datum",
                                     (BESTELLUEBERSICHT, r["rechnungsnr"])).fetchall()
    return page(FORM, r=type("R", (), dict(r)), KAT=KATEGORIEN, STATUS=STATUS, ZAHLUNG=ZAHLUNG, BELEGARTEN=BELEGARTEN_ALLE,
                LIEFERANTEN=lieferanten_liste(settings()), AUSWAHL=auswahl, LIEFERSCHEINE=lieferscheine)


@app.route("/<int:rid>/null-ok", methods=["POST"])
def null_ok(rid):
    """Rechnung mit 0,00 EUR ist in Ordnung: gilt als bezahlt (ohne Zahlung) und steht nicht mehr unter 'Zu pruefen'."""
    r = lade(rid)
    if r["rechnungsnr"] and not (r["brutto"] or 0):
        db().execute("INSERT OR REPLACE INTO quittiert(rechnungsnr,bemerkung,am) VALUES(?,?,?)",
                     (r["rechnungsnr"], "0,00-Rechnung bestätigt", date.today().isoformat()))
        db().commit()
        zahlungen_synchronisieren()
        flash(f"Rechnung {r['rechnungsnr']} mit 0,00 € als in Ordnung verbucht.")
    return redirect(url_for("index"))


@app.route("/<int:rid>/loeschen", methods=["POST"])
def loeschen(rid):
    r = lade(rid)
    if r["datei"]:
        (BELEGE / r["datei"]).unlink(missing_ok=True)
    db().execute("DELETE FROM rechnungen WHERE id=?", (rid,))
    db().commit()
    zahlungen_synchronisieren()
    flash("Rechnung gelöscht.")
    return redirect(url_for("index"))


@app.route("/<int:rid>/beleg")
def beleg(rid):
    r = lade(rid)
    if not r["datei"]:
        abort(404)
    return send_file(BELEGE / r["datei"])


@app.route("/einstellungen", methods=["GET", "POST"])
def einstellungen():
    if request.method == "POST":
        for k in SETTINGS_DEFAULT:
            db().execute("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (k, request.form.get(k, "").strip()))
        db().commit()
        flash("Einstellungen gespeichert.")
        return redirect(url_for("einstellungen"))
    return page(EINST, s=settings())


# ---------------------------------------------------------------- Automatischer Eingang
def regeln_parsen(text):
    out = []
    for zeile in (text or "").splitlines():
        if "=" in zeile:
            art, _, kw = zeile.partition("=")
            art = art.strip()
            if art in BELEGARTEN:
                out.append((art, [k.strip().lower() for k in kw.split(",") if k.strip()]))
    return out


BETRAG_RE = re.compile(r"(?<![\d.,])(\d{1,3}(?:[. \u00a0\u202f]\d{3})+,\d{2}|\d+,\d{2})(?!\d)")
BRUTTO_KW = re.compile(r"gesamtbetrag|rechnungsbetrag|endbetrag|zu zahlen|zahlbetrag|gesamtsumme|"
                       r"summe brutto|brutto|total|gesamt|summe|betrag", re.I)
INKL_RE = re.compile(r"inkl\.?\s*(?:mwst|ust|mehrwertsteuer|umsatzsteuer)|incl\.?\s*(?:mwst|ust)|"
                     r"gesamt\w*\s*brutto|brutto\s*gesamt", re.I)
NETTO_RE = re.compile(r"netto|ohne\s*(?:mwst|ust|mehrwertsteuer)|zwischensumme", re.I)


def _zahl(t):
    return float(re.sub(r"[. \u00a0\u202f]", "", t).replace(",", "."))


def _betraege(zeilen, i):
    """Betraege der Zeile i; steht keiner dort, der erste der Folgezeile."""
    gef = [_zahl(x) for x in BETRAG_RE.findall(zeilen[i])]
    if not gef and i + 1 < len(zeilen):
        gef = [_zahl(x) for x in BETRAG_RE.findall(zeilen[i + 1])][:1]
    return gef


BETRAG_STRIKT_RE = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+,\d{2}|\d+,\d{2})(?!\d)")


def _tabellenbetrag(zeilen):
    """Tabelle mit Spaltenueberschriften ('... Netto ... USt.-Betrag ... Rg.-Betrag EUR'): der groesste Betrag der
    Wertezeile darunter ist das Brutto. Strikter Betragsmuster (kein Leerzeichen als Tausenderpunkt), damit der
    Steuersatz-Wert ('19 378,88') nicht mit dem Betrag verschmilzt."""
    for i, z in enumerate(zeilen[:-1]):
        zl = z.lower()
        if "netto" in zl and re.search(r"betrag|brutto|gesamt|summe", zl):
            for k in range(i + 1, min(i + 5, len(zeilen))):
                gef = [_zahl(x) for x in BETRAG_STRIKT_RE.findall(zeilen[k])]
                if len(gef) >= 2:
                    return max(gef)
    return None


def finde_betrag(text):
    """Liest Brutto und MwSt-Satz aus Rechnungstext. Gibt (brutto, satz) oder (None, None) zurueck.
    Bei Gutschriften ist der Betrag negativ."""
    for m in re.finditer(r"Zubezahlen\s*\n\s*Endbetrag\s*\n(.{0,400})", text, re.S):  # REPA-Layout: Werte unter den Beschriftungen (Seite 1 'Segue' leer)
        zahlen = re.findall(r"\d[\d.]*,\d{2}", m.group(1))
        if len(zahlen) >= 3:  # Imponibile, Importo da pagare (nach Skonto), Totale Documento
            return _betrag_de(zahlen[-1]), 0.0 if re.search(r"steuerfrei", text, re.I) else 19.0
    m = re.search(r"Endbetrag\s*\n((?:\s*-?\d[\d.]*,\d{2}\s*\n){2,})\s*EUR\b", text)  # Spalten-Layout: ... Summe, MwSt, Endbetrag, EUR
    if m:
        zahlen = re.findall(r"-?\d[\d.]*,\d{2}", m.group(1))
        b = _betrag_de(zahlen[-1])
        if b:
            return b, 19.0
    m = re.search(r"Gesamtrechnungsbetrag.{0,200}?(\d[\d.]*,\d{2})\s*\n\s*(\d[\d.]*,\d{2})\s*\n", text, re.S)  # Nexi: ..., MwSt, Gesamtrechnungsbetrag
    if m:
        return _betrag_de(m.group(2)), 19.0
    m = re.search(r"Nettobetrag[^\n]*Rechnungsbetrag[^\n]*\n\s*((?:-?\d[\d.]*,\d{2}\s*){2,5})\n", text)  # Kopfzeile + Werte darunter
    if m:
        b = _betrag_de(re.findall(r"-?\d[\d.]*,\d{2}", m.group(1))[-1])
        if b:
            return b, 19.0
    zeilen = text.splitlines()
    inkl, kandidaten, netto = [], [], []
    for i, z in enumerate(zeilen):
        zl = z.lower()
        if NETTO_RE.search(z):
            netto += _betraege(zeilen, i)
        if INKL_RE.search(z):
            inkl += _betraege(zeilen, i)
            continue
        if "brutto" in zl and "netto" in zl:  # beides in einer Zeile: nur Betraege hinter "brutto"
            z = z[zl.index("brutto"):]
            zl = zl[zl.index("brutto"):]
            zeilen = zeilen[:i] + [z] + zeilen[i + 1:]
        if BRUTTO_KW.search(z) and not re.search(r"zwischensumme|netto|mwst|ust|steuer|skonto|ohne", zl):
            kandidaten += _betraege(zeilen, i)
    if inkl:
        brutto = max(inkl)
    elif kandidaten:
        brutto = max(kandidaten)
    else:
        brutto = _tabellenbetrag(zeilen)
        if brutto is None:
            return None, None
    satz = None
    for n in sorted(set(netto), reverse=True):
        if 0 < n < brutto:
            q = (brutto / n - 1) * 100
            for cand in (19, 7):
                if abs(q - cand) < 0.6:
                    satz = cand
                    break
            if satz is not None:
                break
    if satz is None:
        saetze = {int(x) for x in re.findall(r"(\d{1,2})(?:,0+)?\s*%", text) if x in ("19", "7")}
        satz = 19 if 19 in saetze or not saetze else 7
    if re.search(r"Steuerschuldnerschaft des Leistungsempf", text, re.I):  # Reverse-Charge: keine deutsche MwSt
        satz = 0
    if re.search(r"gutschrift", text[:400], re.I):
        brutto = -brutto
    return brutto, float(satz)


def _lokal(tag):
    return tag.rsplit("}", 1)[-1]


def _suche(el, *pfad):
    """Erstes Element, das ueber die lokalen Tag-Namen (je Schritt beliebig tief) erreichbar ist."""
    cur = [el]
    for name in pfad:
        nxt = []
        for c in cur:
            nxt += [x for x in c.iter() if x is not c and _lokal(x.tag) == name]
        cur = nxt
        if not cur:
            return None
    return cur[0]


def _txt(el, *pfad):
    x = _suche(el, *pfad) if el is not None else None
    return (x.text or "").strip() if x is not None else ""


def _num(t):
    try:
        return float(t)
    except (TypeError, ValueError):
        return None


def pdf_xml(pfad):
    """Eingebettete XML-Datei (ZUGFeRD/Factur-X/XRechnung) einer PDF oder None."""
    try:
        for name, daten in PdfReader(str(pfad)).attachments.items():
            if name.lower().endswith(".xml") and daten:
                return daten[0]
    except Exception:  # noqa: BLE001
        pass
    return None


def lese_erechnung(pfad):
    """Liest Nummer, Datum, Betraege usw. aus der eingebetteten XML einer E-Rechnung (CII oder UBL)."""
    if pfad.suffix.lower() != ".pdf":
        return None
    roh = pdf_xml(pfad)
    if not roh:
        return None
    try:
        root = ET.fromstring(roh)
    except ET.ParseError:
        return None
    wurzel = _lokal(root.tag)
    if wurzel == "CrossIndustryInvoice":
        nr = _txt(root, "ExchangedDocument", "ID")
        typ = _txt(root, "ExchangedDocument", "TypeCode")
        d = _txt(root, "ExchangedDocument", "IssueDateTime", "DateTimeString")
        datum = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if re.fullmatch(r"\d{8}", d) else ""
        summ = _suche(root, "SpecifiedTradeSettlementHeaderMonetarySummation")
        brutto = _num(_txt(summ, "GrandTotalAmount"))
        netto = _num(_txt(summ, "TaxBasisTotalAmount"))
        satz, best = None, -1.0
        for t in root.iter():
            if _lokal(t.tag) == "ApplicableTradeTax":
                b, pz = _num(_txt(t, "BasisAmount")), _num(_txt(t, "RateApplicablePercent"))
                if b is not None and pz is not None and b > best:
                    satz, best = pz, b
        if satz is None:
            satz = _num(_txt(root, "RateApplicablePercent"))
        verk = _txt(root, "SellerTradeParty", "Name")
        kauf = _txt(root, "BuyerTradeParty", "Name")
    elif wurzel in ("Invoice", "CreditNote"):
        nr = _txt(root, "ID")
        typ = _txt(root, "InvoiceTypeCode") or ("381" if wurzel == "CreditNote" else "380")
        datum = _txt(root, "IssueDate")
        brutto = _num(_txt(root, "LegalMonetaryTotal", "TaxInclusiveAmount"))
        netto = _num(_txt(root, "LegalMonetaryTotal", "TaxExclusiveAmount"))
        satz = _num(_txt(root, "TaxSubtotal", "TaxCategory", "Percent"))
        verk = _txt(root, "AccountingSupplierParty", "RegistrationName") or _txt(root, "AccountingSupplierParty", "Name")
        kauf = _txt(root, "AccountingCustomerParty", "RegistrationName") or _txt(root, "AccountingCustomerParty", "Name")
    else:
        return None
    m = re.fullmatch(r"(\d{7})\s*/\s*\d+", nr)  # Kasse schreibt '2610205 / 1'
    if m:
        nr = m.group(1)
    if brutto is not None and typ in ("381", "396"):
        brutto = -abs(brutto)
    if satz is not None:
        satz = float(round(satz))
    return dict(nr=nr, datum=datum, brutto=brutto, netto=netto, satz=satz if satz is not None else 19.0,
                verkaeufer=verk, kaeufer=kauf, typ=typ)


def _lief_zeilen(cfg):
    """Zeilenformat der Lieferantenliste: 'Name [| Alias ...] [= Kategorie] [; abzug]'.
    Aliase helfen beim Finden im PDF-Text; 'abzug' = die Zahlung darf niedriger sein als die Rechnung."""
    out = []
    for z in ((cfg.get("lieferanten_zusatz") or "") + "\n" + (cfg.get("lieferanten") or "")).splitlines():
        kopf, _, opt = z.partition(";")
        namen, _, kat = kopf.partition("=")
        teile = [t.strip() for t in namen.split("|") if t.strip()]
        if teile:
            out.append(dict(name=teile[0], suche=teile, kategorie=kat.strip(), abzug="abzug" in opt.lower(),
                            lastschrift="lastschrift" in opt.lower()))
    return out


def lieferanten_liste(cfg):
    return sorted({l["name"] for l in _lief_zeilen(cfg)}, key=_norm)  # Anzeige immer alphabetisch (Suchreihenfolge bleibt)


def lieferanten_suchliste(cfg):
    return [(l["name"], l["suche"]) for l in _lief_zeilen(cfg)]


def lieferanten_lastschrift(cfg):
    """Lieferanten, die selbst per Lastschrift einziehen (Skonto wird dort automatisch abgezogen) - kein Skonto-Hinweis noetig."""
    return {l["name"] for l in _lief_zeilen(cfg) if l["lastschrift"]}


def ist_lastschrift_text(text):
    """Rechnungstext nennt Einzug per Lastschrift (SEPA-LS, Mandat, Glaeubiger-ID, 'wird abgebucht')."""
    return bool(re.search(r"SEPA-?\s?(?:Basis-?)?(?:LS|Lastschrift)|per Lastschrift|Lastschrifteinzug|Mandats(?:nr|referenz)|"
                          r"wird automatisch[^\n]{0,40}abgebucht", text, re.I))


def lieferanten_abzug(cfg):
    return {l["name"] for l in _lief_zeilen(cfg) if l["abzug"]}


def lieferant_aliase(cfg):
    return {l["name"]: l["suche"] for l in _lief_zeilen(cfg)}


def lieferant_kategorie(cfg, name):
    for l in _lief_zeilen(cfg):
        if l["name"] == name and l["kategorie"] in KATEGORIEN:
            return l["kategorie"]
    return "Sonstiges"


def finde_lieferant(text, dateiname, liste):
    """liste: Namen oder (Name, [Suchbegriffe]) - gibt den Namen des ersten Lieferanten zurueck, dessen Begriff im Text steht."""
    heu = text + "\n" + dateiname
    eintraege = [(x, [x]) if isinstance(x, str) else x for x in liste]
    for name, begriffe in eintraege:
        for bg in begriffe:
            if re.search(r"(?<!\w)" + re.escape(bg) + r"(?!\w)", heu, re.I):
                return name
    # zweiter Durchgang ohne Rechtsform ('büroshop24 GmbH' findet auch 'büroshop24')
    for name, begriffe in eintraege:
        for bg in begriffe:
            kurz = re.sub(r"[\s,]+(gmbh\s*&\s*co\.?\s*(?:kg|ohg)|gmbh|ag|kg|ohg|gbr|ug|mbh|e\.?\s?k\.?|se)\.?$", "", bg,
                          flags=re.I)
            if kurz != bg and len(kurz) >= 4 and re.search(r"(?<!\w)" + re.escape(kurz) + r"(?!\w)", heu, re.I):
                return name
    return ""


_OCR = {}


def _ocr_engine():
    """RapidOCR (pip install rapidocr onnxruntime pymupdf) - laedt erst beim ersten Scan; fehlt es, bleibt Scan-Text leer."""
    if "e" not in _OCR:
        try:
            from rapidocr import RapidOCR
            _OCR["e"] = RapidOCR()
        except Exception as e:  # noqa: BLE001
            print("OCR nicht verfuegbar:", e)
            _OCR["e"] = None
    return _OCR["e"]


def ocr_text(pfad, max_seiten=3):
    """Text aus einem gescannten PDF / Bild per OCR. Ergebnis wird in data/ocr zwischengespeichert."""
    pfad = Path(pfad)
    try:
        roh = pfad.read_bytes()
    except OSError:
        return ""
    cache = DATA / "ocr" / f"{hashlib.sha1(roh).hexdigest()}_{max_seiten}.txt"
    if cache.exists():
        return cache.read_text(encoding="utf-8")
    eng = _ocr_engine()
    if eng is None:
        return ""
    try:
        import pymupdf
        seiten = []
        if pfad.suffix.lower() == ".pdf":
            doc = pymupdf.open(stream=roh, filetype="pdf")
            seiten = [pg.get_pixmap(dpi=200).tobytes("png") for pg in list(doc)[:max_seiten]]
        else:
            seiten = [roh]
        teile = []
        for png in seiten:
            res = eng(png)
            teile.append("\n".join(res.txts) if res is not None and res.txts else "")
        text = "\n".join(teile)
    except Exception as e:  # noqa: BLE001
        print("OCR-Fehler:", pfad.name, e)
        return ""
    cache.parent.mkdir(exist_ok=True)
    cache.write_text(text, encoding="utf-8")
    return text


_PDF_CACHE = {}   # (Pfad, Aenderungszeit, Groesse, Seiten) -> Text: dieselbe Datei wird nicht bei jedem Seitenaufruf neu gelesen


def pdf_text(pfad, max_seiten=3):
    try:
        st = Path(pfad).stat()
        schluessel = (str(pfad), st.st_mtime_ns, st.st_size, max_seiten)
    except OSError:
        return _pdf_text_lesen(pfad, max_seiten)
    if schluessel not in _PDF_CACHE:
        if len(_PDF_CACHE) > 600:
            _PDF_CACHE.clear()
        _PDF_CACHE[schluessel] = _pdf_text_lesen(pfad, max_seiten)
    return _PDF_CACHE[schluessel]


def _pdf_text_lesen(pfad, max_seiten=3):
    text = ""
    if Path(pfad).suffix.lower() == ".pdf":
        try:
            r = PdfReader(str(pfad))
            text = "\n".join((pg.extract_text() or "") for pg in r.pages[:max_seiten])
        except Exception:  # noqa: BLE001
            text = ""
    if len(re.sub(r"\s", "", text)) < 40:  # Scan ohne Textebene (oder Bild): OCR
        text = ocr_text(pfad, max_seiten or 50) or text
    return text


def klassifiziere(text, dateiname, regeln):
    heu = (text + "\n" + dateiname).lower()
    for art, kws in regeln:
        for k in kws:
            if k.startswith("nr:"):
                if re.search(r"(?<!\d)" + re.escape(k[3:].strip()) + r"\d{4}(?!\d)", heu):
                    return art
            elif k in heu:
                return art
    return UNKLAR


_DAT = r"(\d{1,2})\.(\d{1,2})\.(\d{4})"
_RE_DATUM_LABEL = (r"(?:Rechnungs-?\s?datum|Rechnung(?:s)?\s+vom|Belegdatum|Beleg-Datum|Rechnungsdatum|Invoice\s+date|"
                   r"Datum\s+der\s+Rechnung|Ausstellungsdatum|Re\.?-?\s?Datum|Datum)")


_MONATE = {"jan": 1, "januar": 1, "feb": 2, "februar": 2, "mar": 3, "mär": 3, "maer": 3, "märz": 3, "maerz": 3, "march": 3,
           "apr": 4, "april": 4, "mai": 5, "may": 5, "jun": 6, "juni": 6, "june": 6, "jul": 7, "juli": 7, "july": 7,
           "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "okt": 10, "oct": 10, "oktober": 10, "october": 10,
           "nov": 11, "november": 11, "dez": 12, "dec": 12, "dezember": 12, "december": 12}


def _datum_mit_monatsname(text, nur_label):
    """'03-Sep-2026', '21. Oktober 2026' (mit Beschriftung 'Rechnungsdatum' / ohne)."""
    vor = r"(?:Rechnungs-?\s?datum|Rechnung\s+vom|Belegdatum|Datum)\s*:?\s*" if nur_label else r"(?<!\d)"
    for m in re.finditer(vor + r"(\d{1,2})\.?[\s-]+([A-Za-zäöüÄÖÜ]{3,9})\.?[\s-]+(\d{4})\b", text, re.I):
        mon = _MONATE.get(m.group(2).lower())
        if mon:
            d = _iso_datum(m.group(1), mon, m.group(3))
            if d:
                return d
    return ""


def _iso_datum(t, m_, j):
    try:
        d = date(int(j), int(m_), int(t))
        return d.isoformat() if 2000 <= d.year <= 2100 else None
    except ValueError:
        return None


def finde_rechnungsdatum(text):
    """Nur ein ausdruecklich beschriftetes Rechnungsdatum (Rechnungsdatum, Belegdatum, 'Rechnung vom', 'vom 30/09/26'), sonst ''."""
    m = re.search(r"(?:RECHNUNG|FATTURA)[^\n]{0,30}?vom\s+(\d{1,2})/(\d{1,2})/(\d{2,4})", text, re.I)  # '... nr. 5963 vom 30/09/26'
    if m:
        j = int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0)
        d = _iso_datum(m.group(1), m.group(2), j)
        if d:
            return d
    for m in re.finditer(r"(?<![\w-])" + _RE_DATUM_LABEL + r"\s*:?\s*(?:\n\s*)?" + _DAT + r"\b", text, re.I):
        d = _iso_datum(m.group(1), m.group(2), m.group(3))
        if d:
            return d
    return _datum_mit_monatsname(text, True)


def finde_datum(text, fallback):
    """Rechnungsdatum: zuerst Angaben mit Beschriftung, dann das erste Datum im Text, sonst fallback."""
    d = finde_rechnungsdatum(text)
    if d:
        return d
    for t, m_, j in re.findall(r"\b" + _DAT + r"\b", text):
        d = _iso_datum(t, m_, j)
        if d:
            return d
    return fallback


def finde_nummer(text):
    m = re.search(r"Geb[üu]hrenrechnung\s*Nr\.?\s*(\d{4})\s*-\s*(\d+)", text, re.I)  # 'Gebührenrechnung Nr.2026- 2028'
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    for m in re.finditer(r"(?:Rechnungs?-?\s?(?:nummer|nr\.?)|Abrechnungs-?\s?(?:nummer|nr\.?)|Gutschrifts?-?\s?(?:nummer|nr\.?)|Beleg-?\s?Nr\.?)\s*:?\s*([A-Za-z0-9][A-Za-z0-9\-/]*)",
                         text, re.I):
        if re.search(r"\d", m.group(1)):  # 'Kunden-Nr' o. ae. ist keine Nummer
            return m.group(1)
    # Tabellenlayout: Spaltenueberschriften ('Rechnungs-Nr. Kunden-Nr. Datum ...'), Werte in den Zeilen darunter
    zeilen = text.splitlines()
    for i, z in enumerate(zeilen[:-1]):
        if re.search(r"Rechnungs?-?\s?(?:nummer|nr)", z, re.I) and len(re.findall(r"nr\.?|nummer|datum", z, re.I)) >= 2:
            for k in range(i + 1, min(i + 4, len(zeilen))):
                for tok in zeilen[k].split():
                    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\-/]{3,}", tok) and re.search(r"\d", tok):
                        return tok
    m = re.search(r"(?:Offene Rechnung|Vorkasse|Nachnahme)\s+(\d{6,10})\b", text)  # Spalten-Layout: Verrechnungsart + Rechnungs-Nr.
    if m:
        return m.group(1)
    m = re.search(r"\bRechnung:?\s+(\d{5,8})\b", text)  # 'Rechnung 564240' / 'Rechnung:  564240'
    if m:
        return m.group(1)
    m = re.search(r"\bRg\.?\s*(?:-?Nr\.?)?\s*(\d{5,})", text)  # z. B. Verwendungszweck 'Rg. 152545060'
    if m:
        return m.group(1)
    g = re.search(r"Gutschrift\s*(?:Nr\.?)?\s*:?\s*([A-Za-z0-9][A-Za-z0-9\-/]*)", text[:400], re.I)
    return g.group(1) if g else ""


def bank_doppelt(c, b, dokument):
    """Gleiche Buchung (Betrag, Name, Verwendungszweck) mit bis zu 3 Tagen Abstand aus einer ANDEREN Datei = dieselbe Buchung
    (vorgemerkt, spaeter mit neuem Datum gebucht)."""
    try:
        d = date.fromisoformat(b["datum"])
    except ValueError:
        return False
    return bool(c.execute("SELECT 1 FROM bank WHERE betrag=? AND name=? AND zweck=? AND dokument<>? AND datum BETWEEN ? AND ?",
                          (b["betrag"], b["name"], b["zweck"], dokument,
                           (d - timedelta(days=3)).isoformat(), (d + timedelta(days=3)).isoformat())).fetchone())


def bank_buchung_aufnehmen(c, b, dokument):
    """Nimmt eine Buchung auf. True = neu. Eine Buchung, die schon als 'vorgemerkt' da ist und in einer spaeteren Datei
    gebucht auftaucht, wird nur auf 'gebucht' gesetzt (neues Datum), nicht doppelt angelegt."""
    key = hashlib.sha1(f"{b['datum']}|{b['betrag']:.2f}|{b['name']}|{b['zweck']}".encode()).hexdigest()
    vm = 1 if b.get("vorgemerkt") else 0
    try:
        d = date.fromisoformat(b["datum"])
    except ValueError:
        return False
    dup = c.execute("SELECT id, vorgemerkt FROM bank WHERE betrag=? AND name=? AND zweck=? AND dokument<>? AND datum BETWEEN ? AND ?",
                    (b["betrag"], b["name"], b["zweck"], dokument,
                     (d - timedelta(days=3)).isoformat(), (d + timedelta(days=3)).isoformat())).fetchone()
    if not dup and not vm:  # vorgemerkt wird oft erst nach ein bis zwei Wochen gebucht (dann mit neuem Datum)
        dup = c.execute("SELECT id, vorgemerkt FROM bank WHERE vorgemerkt=1 AND betrag=? AND name=? AND zweck=? AND dokument<>? AND datum BETWEEN ? AND ?",
                        (b["betrag"], b["name"], b["zweck"], dokument,
                         (d - timedelta(days=21)).isoformat(), d.isoformat())).fetchone()
    if dup:
        if dup[1] and not vm:
            try:
                c.execute("UPDATE bank SET datum=?, vorgemerkt=0, dokument=?, schluessel=? WHERE id=?", (b["datum"], dokument, key, dup[0]))
            except sqlite3.IntegrityError:
                c.execute("UPDATE bank SET datum=?, vorgemerkt=0, dokument=? WHERE id=?", (b["datum"], dokument, dup[0]))
        return False
    cur = c.execute("INSERT OR IGNORE INTO bank(datum,betrag,name,zweck,dokument,schluessel,vorgemerkt) VALUES(?,?,?,?,?,?,?)",
                    (b["datum"], b["betrag"], b["name"], b["zweck"], dokument, key, vm))
    return bool(cur.rowcount)


def _kontoauszug_importieren(c, f, fertig):
    """Liest eine Kontoauszugsdatei aus dem Eingangsordner in die Tabelle bank. True, wenn es einer war."""
    try:
        daten = f.read_bytes()
        buchungen = parse_kontoauszug(daten, f.name)
    except Exception:  # noqa: BLE001
        return False
    if not buchungen:
        return False
    for b in buchungen:
        bank_buchung_aufnehmen(c, b, f.name)
    c.commit()
    (DATA / "kontoauszuege").mkdir(exist_ok=True)
    (DATA / "kontoauszuege" / f"{datetime.now():%Y%m%d-%H%M%S}_{secure_filename(f.name)}").write_bytes(daten)
    shutil.move(str(f), str(fertig / f"{int(time.time())}_{f.name}"))
    return True


def lese_bestelluebersicht(text):
    """Bestelluebersicht aus dem Shop: Kunde (Rechnungsadresse), Gesamtbetrag brutto, Bestellnummer/-datum, Zahlart, Gebuehr, Auszahlung."""
    if not re.match(r"\s*Bestell[üu]bersicht", text, re.I):
        return None
    def betrag(muster):
        m = re.search(muster + r"\s*\n?\s*(-?\d[\d.]*,\d{2})\s*€", text, re.I)
        return _betrag_de(m.group(1)) if m else None
    gesamt = betrag(r"Gesamtbetrag\s+brutto")
    name = ""
    m = re.search(r"Rechnungsadresse\s*\n\s*Lieferadresse\s*\n\s*([^\n]+)", text)
    if m:
        name = m.group(1).strip()
    nr = (re.search(r"Bestellnummer\s*\n\s*(\d+)", text) or re.search(r"Bestellung Nr\.\s*(\d+)", text) or [None, ""])[1]
    d = re.search(r"Bestelldatum\s*\n\s*(\d{1,2})\.(\d{1,2})\.(\d{4})", text)
    zahlart = (re.search(r"Zahlungsart\s*\n\s*([^\n]+)", text) or [None, ""])[1].strip()
    m = re.search(r"Geb[üu]hr[^€]*?(-?\d[\d.]*,\d{2})\s*€", text, re.S)
    gebuehr = _betrag_de(m.group(1)) if m else None
    netto = betrag(r"Nettoeingang[^\n]*")
    rn = re.search(r"Rechnungsnummer\s*\n\s*([^\n]+)", text)  # im Shop (Bestellung > Bestelluebersicht) eingetragen
    return dict(name=name, brutto=gesamt, nr=nr, zahlart=zahlart, gebuehr=gebuehr, auszahlung=netto,
                rechnungsnr=rn.group(1).strip() if rn else "",
                datum=_iso_datum(d.group(1), d.group(2), d.group(3)) if d else "")


def _bestell_notiz(b, dateiname):
    teile = [dateiname.split(" | ")[0], f"Bestellung {b['nr']}" if b["nr"] else "",
             f"Rechnungsnr. {b['rechnungsnr']}" if b.get("rechnungsnr") else "", b["zahlart"]]
    if b["gebuehr"] is not None:
        teile.append(f"Gebühr {abs(b['gebuehr']):.2f} €".replace(".", ","))
    if b["auszahlung"] is not None:
        teile.append(f"Auszahlung {b['auszahlung']:.2f} €".replace(".", ","))
    return " | ".join(t for t in teile if t)


def bestellung_zuordnen():
    """Ordnet Bestelluebersichten ohne Rechnung automatisch der Ausgangsrechnung zu: gleicher Gesamtbetrag brutto UND passender
    Name (nur bei genau einem Treffer)."""
    for b in db().execute("SELECT id, lieferant, brutto, notiz FROM rechnungen WHERE belegart=? AND COALESCE(zu_rechnung,'')=''",
                          (BESTELLUEBERSICHT,)).fetchall():
        m = re.search(r"Rechnungsnr\. (\S+)", b["notiz"] or "")  # Nummer steht auf der Bestelluebersicht: direkte Zuordnung
        if m and db().execute("SELECT 1 FROM rechnungen WHERE belegart IN (?,?) AND rechnungsnr=?",
                              AUSGANG_RECHNUNGEN[:2] + (m.group(1),)).fetchone():
            db().execute("UPDATE rechnungen SET zu_rechnung=? WHERE id=?", (m.group(1), b["id"]))
            continue
        bn = _norm(b["lieferant"] or "")
        if not bn or not b["brutto"]:
            continue
        kand = []
        for r in db().execute("SELECT rechnungsnr, lieferant FROM rechnungen WHERE belegart IN (?,?) AND rechnungsnr<>'' "
                              "AND ABS(ABS(brutto)-?)<0.005", AUSGANG_RECHNUNGEN[:2] + (abs(b["brutto"]),)).fetchall():
            rn = _norm(r["lieferant"] or "")
            if rn and (rn in bn or bn in rn):
                kand.append(r["rechnungsnr"])
        if len(kand) == 1:
            db().execute("UPDATE rechnungen SET zu_rechnung=? WHERE id=?", (kand[0], b["id"]))
    db().commit()


def bestelluebersicht_erkennen():
    """Kuerzlich abgelegte PDFs, die eine Bestelluebersicht sind (aber als Eingangsrechnung o. ae. eingelesen wurden), umstellen."""
    for r in db().execute("SELECT id, datei, notiz FROM rechnungen WHERE datei IS NOT NULL AND belegart IN (?,?) "
                          "AND angelegt>=? AND inhalt_geprueft IS NULL",
                          (EINGANG, UNKLAR, (datetime.now() - timedelta(days=3)).isoformat(timespec="seconds"))).fetchall():
        db().execute("UPDATE rechnungen SET inhalt_geprueft=1 WHERE id=?", (r["id"],))  # jedes Dokument nur einmal lesen
        pfad = BELEGE / r["datei"]
        if not (pfad.exists() and pfad.suffix.lower() == ".pdf"):
            continue
        b = lese_bestelluebersicht(pdf_text(pfad, max_seiten=2))
        if b and b["brutto"]:
            db().execute("UPDATE rechnungen SET belegart=?, lieferant=?, rechnungsnr=?, brutto=?, mwst_satz=0, kategorie='Sonstiges', "
                         "konto='', notiz=?, datum=COALESCE(NULLIF(?,''), datum) WHERE id=?",
                         (BESTELLUEBERSICHT, b["name"] or "Bestellübersicht", f"Bestellung {b['nr']}", b["brutto"],
                          _bestell_notiz(b, r["notiz"] or ""), b["datum"], r["id"]))
    db().commit()


LS_ORDNER = "Lieferscheine"
_LS_NR = r"\d{2}[A-Z]{2}\d{5,}|[A-Z]{1,3}\d{2}[A-Z]\d{4,}"   # z. B. 26LS085281 (JURA), JG26L17487 (JURA Gastro)


def _seiten_texte(pfad):
    """Text je Seite eines PDFs: eingebetteter Text, bei Scans OCR (je Seite in data/ocr zwischengespeichert)."""
    import pymupdf
    roh = Path(pfad).read_bytes()
    h = hashlib.sha1(roh).hexdigest()
    out = []
    for i, pg in enumerate(pymupdf.open(stream=roh, filetype="pdf")):
        t = pg.get_text() or ""
        if len(re.sub(r"\s", "", t)) < 40:
            cache = DATA / "ocr" / f"{h}_s{i}.txt"
            if cache.exists():
                t = cache.read_text(encoding="utf-8")
            else:
                eng = _ocr_engine()
                t = ""
                if eng is not None:
                    res = eng(pg.get_pixmap(dpi=200).tobytes("png"))
                    t = "\n".join(res.txts) if res is not None and res.txts else ""
                cache.parent.mkdir(exist_ok=True)
                cache.write_text(t, encoding="utf-8")
        out.append(t)
    return out


def _seite_art(t):
    """('ls', Nr) = erste Seite eines Lieferscheins, ('serial', Nr) = Seriennummernliste zu Lieferschein Nr,
    ('pick', '') = Pickliste, ('fort', '') = Folgeseite, ('anders', '') = etwas anderes (z. B. Rechnung)."""
    kopf = t[:2500]
    if re.search(r"Seriennummern\s+f[üu]r\s+Lieferschein", kopf, re.I):
        m = re.search(r"\b(" + _LS_NR + r")\b", kopf)
        return "serial", (m.group(1).upper() if m else "")
    if re.search(r"Pickliste", kopf, re.I):  # Pickliste des BND-Shops = eigener Lieferschein mit eigener Nummer
        m = re.search(r"Lieferschein\s*[:.]?\s*(\d{5,})", kopf, re.I)
        return "pick", (m.group(1) if m else "")
    if re.search(r"Rechnungs?-?\s?(?:nr|nummer|datum)\b", kopf, re.I):
        return "anders", ""
    # 'Lieferschein Nr. 26LS084420', 'Lieferschein: 26LS083746', 'Lieferschein: JG26L17536', 'Lieferschein 271443'
    m = re.search(r"Lieferschein\s*-?\s*(?:Nr\.?|nummer)?\s*[:.]?\s*(" + _LS_NR + r"|[A-Z]{1,3}\d{2}[A-Z]\d{4,}|\d{5,})\b", kopf, re.I)
    if m:
        return "ls", m.group(1).upper()
    if re.search(r"Lieferschein", kopf) and not re.search(r"Rechnung", kopf, re.I):  # Lieferschein ohne Nummer hinter dem Titel (SAD, Uwe Rolf)
        m = re.search(r"(?:Beleg-?\s?Nr|Auftragsnr|Lieferschein-?\s?Nr)\.?\s*[:.]?\s*([A-Z0-9][A-Z0-9/\-]{3,})", kopf, re.I)
        if m:
            return "ls", m.group(1).upper()
    if re.search(r"WIR\s?machen\s?DRUCK", kopf, re.I) and not re.search(r"Rechnung", kopf, re.I):
        m = re.search(r"(\d{6,}-\d{2})", kopf)
        if m:
            return "ls", m.group(1)
    if re.search(r"Seite\s*[2-9]\s*(?:/|von)", kopf + t[-300:], re.I):
        return "fort", ""
    return "anders", ""


def _pdf_schreiben(ziel, quellen):
    """Schreibt ein PDF aus Seiten [(Pfad, [Seitenindex, ...]), ...]. Bestehende Zieldatei wird ersetzt."""
    w = PdfWriter()
    for pfad, seiten in quellen:
        r = PdfReader(str(pfad))
        for i in seiten:
            w.add_page(r.pages[i])
    ziel.parent.mkdir(parents=True, exist_ok=True)
    tmp = ziel.with_suffix(".tmp")
    with open(tmp, "wb") as fh:
        w.write(fh)
    tmp.replace(ziel)


def _ls_beleg_eintragen(c, pfad, nr, hersteller, text, quelle):
    """Legt den abgelegten Lieferschein als Beleg an (Belegart 'Lieferschein') bzw. aktualisiert die PDF, wenn er schon da ist."""
    daten = Path(pfad).read_bytes()
    rec = c.execute("SELECT id, datei FROM rechnungen WHERE belegart='Lieferschein' AND rechnungsnr=?", (nr,)).fetchone()
    if rec and rec["datei"]:
        (BELEGE / rec["datei"]).write_bytes(daten)
        return
    name = f"{uuid.uuid4().hex}.pdf"
    (BELEGE / name).write_bytes(daten)
    c.execute("INSERT INTO rechnungen(datum,lieferant,rechnungsnr,brutto,mwst_satz,kategorie,konto,status,notiz,datei,guid,angelegt,"
              "belegart,hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (finde_datum(text, date.today().isoformat()), hersteller if hersteller != "_unklar" else "Hersteller unbekannt",
               nr, 0, 0, "Sonstiges", "", "noch nicht gesendet", f"Lieferschein {nr} (aus {quelle})", name, str(uuid.uuid4()),
               datetime.now().isoformat(timespec="seconds"), "Lieferschein", hashlib.sha1(daten).hexdigest()))


def lieferschein_ablegen(f, ordner, fertig, cfg, c=None):
    """Rein aus Lieferscheinen bestehendes PDF (auch ein Sammel-Scan): in einzelne Lieferscheine trennen, Seriennummernliste
    und Pickliste zum jeweiligen Lieferschein dazu, ablegen unter Eingang\\Lieferscheine\\<Hersteller>\\<Lieferscheinnummer>.pdf.
    Gehoert eine Seriennummernliste zu einem Lieferschein, der noch nicht da ist, wartet sie in '_Seriennummern offen'.
    True = erledigt, False = kein reines Lieferschein-PDF (normal einlesen)."""
    try:
        texte = _seiten_texte(f)
    except Exception as e:  # noqa: BLE001
        print("Lieferschein-Pruefung:", f.name, e)
        return False
    arten = [_seite_art(t) for t in texte]
    if not arten or arten[0][0] not in ("ls", "serial", "pick") or any(a == "anders" for a, _ in arten):
        return False
    docs, serials, aktuell = [], [], None
    for i, (art, nr) in enumerate(arten):
        if art == "ls" and aktuell is not None and aktuell["nr"] == nr:  # z. B. REPA: jede Seite nennt die Lieferschein-Nr.
            aktuell["seiten"].append(i)
        elif art == "ls":
            aktuell = dict(nr=nr, seiten=[i], serien=[], text=texte[i])
            docs.append(aktuell)
        elif art == "pick":
            aktuell = dict(nr=nr or f"Pickliste-{int(time.time())}-{i + 1}", seiten=[i], serien=[], text=texte[i], hersteller="BND")
            docs.append(aktuell)
        elif art == "fort":
            if aktuell is None:
                return False
            aktuell["seiten"].append(i)
        else:  # serial
            serials.append((nr, i))
    liste = lieferanten_suchliste(cfg)
    basis = ordner / LS_ORDNER
    offen = basis / "_Seriennummern offen"
    zeit = int(time.time())

    def sauber(x):
        return re.sub(r'[\\/:*?"<>|]+', "_", x).strip() or "unbekannt"

    for nr, i in list(serials):  # Seriennummern zu einem Lieferschein derselben Datei
        d = next((x for x in docs if x["nr"] == nr), None)
        if d:
            d["serien"].append(i)
            serials.remove((nr, i))
    for d in docs:
        hersteller = sauber(finde_lieferant(d["text"], "", liste) or "_unklar")
        if d["nr"].upper().startswith("JG"):  # JURA Gastro liefert auch mit dem Briefkopf der Elektrogeraete-GmbH (Nummer JG26L...)
            hersteller = "Jura Gastro"
        if d.get("hersteller"):
            hersteller = d["hersteller"]
        name = sauber(d["nr"]) + ".pdf"
        ziel = basis / hersteller / name
        if ziel.exists():
            ziel = ziel.with_name(f"{ziel.stem}_{zeit}.pdf")
        quellen = [(f, d["seiten"] + d["serien"])]
        wartend = offen / name  # Seriennummern, die schon vorher da waren
        if wartend.exists():
            quellen.append((wartend, list(range(len(PdfReader(str(wartend)).pages)))))
        _pdf_schreiben(ziel, quellen)
        if wartend.exists():
            wartend.unlink()
        if c is not None:
            _ls_beleg_eintragen(c, ziel, d["nr"], hersteller, "\n".join(texte[i] for i in d["seiten"]), f.name)
    gruppen = {}
    for nr, i in serials:  # Seriennummern ohne Lieferschein in dieser Datei
        gruppen.setdefault(nr or f"ohne-Nr-{zeit}", []).append(i)
    for nr, seiten in gruppen.items():
        name = sauber(nr) + ".pdf"
        vorhanden = next(iter(sorted(basis.glob("*/" + name))), None) if basis.exists() else None
        vorhanden = vorhanden if vorhanden and vorhanden.parent.name != "_Seriennummern offen" else None
        if vorhanden:  # Lieferschein liegt schon im Archiv: Seriennummern hinten anhaengen
            alt = list(range(len(PdfReader(str(vorhanden)).pages)))
            _pdf_schreiben(vorhanden, [(vorhanden, alt), (f, seiten)])
            if c is not None:
                _ls_beleg_eintragen(c, vorhanden, vorhanden.stem, vorhanden.parent.name, "", f.name)
        else:
            ziel = offen / name
            quellen = [(f, seiten)]
            if ziel.exists():
                quellen.insert(0, (ziel, list(range(len(PdfReader(str(ziel)).pages)))))
            _pdf_schreiben(ziel, quellen)
    if c is not None:
        c.commit()
    shutil.move(str(f), str(fertig / f"lieferschein_{zeit}_{f.name}"))
    return True


def eingang_einlesen():
    """Liest alle neuen PDFs/Bilder aus dem Eingangsordner. Eigene DB-Verbindung (laeuft auch im Thread)."""
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    cfg = dict(SETTINGS_DEFAULT)
    cfg.update({r["k"]: r["v"] for r in c.execute("SELECT k, v FROM settings")})
    ordner = Path(cfg["eingang_ordner"] or STANDARD_ORDNER)
    fertig = ordner / "verarbeitet"
    try:
        fertig.mkdir(parents=True, exist_ok=True)
    except OSError:  # Laufwerk (z. B. Z:) nicht erreichbar
        c.close()
        return 0
    regeln = regeln_parsen(cfg["regeln"])
    n = 0
    for f in sorted(ordner.iterdir()):
        if f.is_file() and f.suffix.lower() in (".csv", ".xml", ".camt"):
            # Kontoauszug (CSV-CAMT / CAMT.053): einlesen; andere CSV/XML-Dateien bleiben unberuehrt liegen
            if time.time() - f.stat().st_mtime >= 3 and _kontoauszug_importieren(c, f, fertig):
                n += 1
            continue
        if not f.is_file() or f.suffix.lower() not in ERLAUBT:
            continue
        if time.time() - f.stat().st_mtime < 3:  # Drucker schreibt evtl. noch
            continue
        try:
            daten = f.read_bytes()
        except OSError:
            continue
        h = hashlib.sha1(daten).hexdigest()
        ziel_alt = fertig / f.name
        if c.execute("SELECT 1 FROM rechnungen WHERE hash=?", (h,)).fetchone():
            shutil.move(str(f), str(fertig / f"doppelt_{int(time.time())}_{f.name}"))
            continue
        text = pdf_text(f)
        if f.suffix.lower() == ".pdf" and re.search(r"Lieferschein", text, re.I):  # Lieferscheine: trennen/zusammenfuehren/ablegen
            lsh = DATA / "lieferschein_hashes.txt"
            if h in (lsh.read_text().split() if lsh.exists() else []):
                shutil.move(str(f), str(fertig / f"doppelt_{int(time.time())}_{f.name}"))
                continue
            if lieferschein_ablegen(f, ordner, fertig, cfg, c):
                with open(lsh, "a") as fh:
                    fh.write(h + "\n")
                n += 1
                continue
        if ist_kontoauszug(text):  # Kontoauszug als PDF: nur Datenquelle, kein Beleg (das Steuerbuero holt ihn selbst)
            (DATA / "kontoauszuege").mkdir(exist_ok=True)
            shutil.move(str(f), str(DATA / "kontoauszuege" / f"{datetime.now():%Y%m%d-%H%M%S}_{secure_filename(f.name)}"))
            continue
        ex = lese_erechnung(f)
        if ex and ex["nr"] and ex["brutto"] is not None and c.execute(
                "SELECT 1 FROM rechnungen WHERE rechnungsnr=? AND ABS(brutto-?)<0.005 AND belegart=?",
                (ex["nr"], ex["brutto"], EINGANG)).fetchone():  # E-Rechnung schon vorhanden (anderes PDF, gleiche Nummer)
            shutil.move(str(f), str(fertig / f"doppelt_{int(time.time())}_{f.name}"))
            continue
        art = klassifiziere(text + ("\n" + ex["nr"] if ex else ""), f.stem, regeln)
        lief = ""
        if art in (UNKLAR, EINGANG):
            lief = finde_lieferant(text + ("\n" + ex["verkaeufer"] if ex else ""), f.stem, lieferanten_suchliste(cfg))
            if lief:
                art = EINGANG
        mtime = date.fromtimestamp(f.stat().st_mtime).isoformat()
        datum = finde_datum(text, mtime)
        if art == "Rechnungsausgangliste" and parse_zeitraum(text):
            datum = parse_zeitraum(text)[1]
        brutto, satz, hinweis = 0, 0, ""
        kat = lieferant_kategorie(cfg, lief) if lief else "Sonstiges"
        if art == EINGANG:
            b, sz = finde_betrag(text)
            if b:
                brutto, satz, hinweis = b, sz, " | Betrag automatisch gelesen - bitte pruefen"
        elif art in AUSGANG_RECHNUNGEN:
            b = finde_endsumme(text)
            if b is not None:
                brutto, satz = b, finde_ausgang_satz(text)
                if ist_storno(text):  # Stornorechnung: Betrag negativ, gleiche Nummer wie die Rechnung
                    brutto, hinweis = -abs(brutto), " | Stornorechnung"
                eb = ebay_abrechnung(text)
                if eb:  # Abrechnungsbericht: Schlussbetrag = Auszahlung aufs Konto, gehoert in den Berichtsmonat
                    satz, hinweis = 0.0, " | eBay-Abrechnung (Schlussbetrag)"
                    datum = eb["bis"] or datum
        elif art == BESTELLUEBERSICHT:  # Shop-Bestelluebersicht: Kunde, Brutto, Gebuehr
            bs = lese_bestelluebersicht(text)
            if bs and bs["brutto"]:
                brutto, lief, hinweis = bs["brutto"], bs["name"] or lief, ""
                datum = bs["datum"] or datum
        elif art == WG_GUTSCHRIFT:  # monatliche WERTGARANTIE-Gutschrift (Einnahme)
            b, sz = finde_betrag(text)
            if b:
                brutto, satz, hinweis = abs(b), sz, " | Betrag automatisch gelesen - bitte pruefen"
        anzeige = lief or art
        nr_beleg = "" if art in ("Primanota", LAVIS) else finde_nummer(text)
        eb_nr = ebay_abrechnung(text) if art == "Rechnungsausgang eBay" else None
        if eb_nr and eb_nr["bis"]:
            nr_beleg = f"eBay-{eb_nr['bis'][:7]}"
        if art == BESTELLUEBERSICHT:
            bs = lese_bestelluebersicht(text)
            if bs:
                nr_beleg, hinweis = f"Bestellung {bs['nr']}", " | " + _bestell_notiz(bs, "").lstrip(" |")
        if ex:  # E-Rechnung: strukturierte Daten sind verlaesslicher als der Text
            nr_beleg = ex["nr"] or nr_beleg
            datum = ex["datum"] or datum
            if art in (EINGANG,) + AUSGANG_RECHNUNGEN and ex["brutto"] is not None and not (art in AUSGANG_RECHNUNGEN and brutto):  # eigene Rechnungen: Endsumme im Text (mit Nachlass/Storno) gilt vor dem XML
                brutto, satz = ex["brutto"], ex["satz"]
                hinweis = " | E-Rechnung (XML) gelesen" if art == EINGANG else ""
            if art in AUSGANG_RECHNUNGEN and ex["kaeufer"]:
                anzeige = ex["kaeufer"]
            elif art == EINGANG and not lief and ex["verkaeufer"]:
                anzeige = ex["verkaeufer"]
        if nr_beleg and art in RECHNUNGSARTEN and brutto and c.execute(
                "SELECT 1 FROM rechnungen WHERE belegart=? AND rechnungsnr=? AND ABS(brutto-?)<0.005",
                (art, nr_beleg, brutto)).fetchone():  # dieselbe Rechnung (Nummer+Betrag) ist schon da, nur anderes PDF
            shutil.move(str(f), str(fertig / f"doppelt_{int(time.time())}_{f.name}"))
            continue
        name = f"{uuid.uuid4().hex}{f.suffix.lower()}"
        (BELEGE / name).write_bytes(daten)
        c.execute("INSERT INTO rechnungen(datum,lieferant,rechnungsnr,brutto,mwst_satz,kategorie,konto,status,"
                  "notiz,datei,guid,angelegt,belegart,hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (datum, anzeige, nr_beleg, brutto, satz, kat, KATEGORIEN[kat] if art == EINGANG else "",
                   "noch nicht gesendet", f.name + hinweis, name,
                   str(uuid.uuid4()), datetime.now().isoformat(timespec="seconds"), art, h))
        c.commit()
        if ziel_alt.exists():
            ziel_alt = fertig / f"{int(time.time())}_{f.name}"
        shutil.move(str(f), str(ziel_alt))
        n += 1
    c.close()
    return n


def backup_nach_z():
    """Sicherung auf das Netzlaufwerk: konsistente DB-Kopie (taeglich datiert, 14 Tage) + neue Belege/Kontoauszuege/OCR."""
    ziel = Path(BACKUP_ORDNER)
    try:
        ziel.mkdir(parents=True, exist_ok=True)
        heute = ziel / f"rechnungen-{date.today():%Y%m%d}.db"
        src = sqlite3.connect(DB)
        dst = sqlite3.connect(heute)
        src.backup(dst)
        dst.close()
        src.close()
        for alt in sorted(ziel.glob("rechnungen-*.db"))[:-14]:
            alt.unlink()
        for ordner in ("belege", "kontoauszuege", "monatspakete", "ocr"):
            quelle = DATA / ordner
            if not quelle.is_dir():
                continue
            for f in quelle.rglob("*"):
                if f.is_file():
                    z = ziel / ordner / f.relative_to(quelle)
                    if not z.exists() or z.stat().st_size != f.stat().st_size:
                        z.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(f, z)
        (ziel / "letzte-sicherung.txt").write_text(datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
        return True
    except Exception as e:  # noqa: BLE001
        print("Sicherung:", e)
        return False


def nachdruck_aktualisieren():
    """Schreibt fuer die Mitarbeiter-Seite 'Rechnungen nachdrucken' (Z:\\Buchhaltung\\Nachdruck) die Liste der zuletzt erstellten
    Ausgangsrechnungen 261xxxx/263xxxx (liste.js) und legt die PDFs als <Nummer>.pdf dazu. Laeuft auch im Hintergrund-Thread."""
    ziel = Path(NACHDRUCK_ORDNER)
    try:
        (ziel / "pdf").mkdir(parents=True, exist_ok=True)
    except OSError:  # Laufwerk nicht erreichbar
        return False
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    try:
        zeilen = c.execute("SELECT id, datum, lieferant, belegart, rechnungsnr, brutto, datei FROM rechnungen WHERE belegart IN (?,?) "
                           "AND datei IS NOT NULL AND rechnungsnr GLOB '26[13][0-9][0-9][0-9][0-9]' "
                           "ORDER BY datum DESC, id DESC LIMIT 500", AUSGANG_RECHNUNGEN[:2]).fetchall()
    finally:
        c.close()
    liste = []
    for r in zeilen:
        quelle = BELEGE / r["datei"]
        pdf = ziel / "pdf" / f"{r['rechnungsnr']}{quelle.suffix.lower()}"
        try:
            if quelle.exists() and (not pdf.exists() or pdf.stat().st_size != quelle.stat().st_size):
                shutil.copy2(quelle, pdf)
        except OSError:
            continue
        if not pdf.exists():
            continue
        name = r["lieferant"] if r["lieferant"] and r["lieferant"] != r["belegart"] else ""
        liste.append(dict(nr=r["rechnungsnr"], kreis=r["rechnungsnr"][:3], datum=r["datum"], name=name,
                          brutto=r["brutto"] or 0, pdf="pdf/" + pdf.name))
    import json
    text = "window.NACHDRUCK = " + json.dumps(dict(stand=datetime.now().strftime("%d.%m.%Y %H:%M"), rechnungen=liste),
                                              ensure_ascii=False) + ";\n"
    try:
        icon = BASE / "static" / "icon.ico"
        if icon.exists() and not (ziel / "icon.ico").exists():
            shutil.copy2(icon, ziel / "icon.ico")
        for name, inhalt in (("liste.js", text), ("index.html", (BASE / "nachdruck_index.html").read_text(encoding="utf-8")),
                             ("Verknuepfung-anlegen.ps1", (BASE / "Nachdruck-Verknuepfung-anlegen.ps1").read_text(encoding="utf-8"))):
            datei = ziel / name
            if not datei.exists() or datei.read_text(encoding="utf-8") != inhalt:
                tmp = datei.with_suffix(".tmp")
                tmp.write_text(inhalt, encoding="utf-8")
                tmp.replace(datei)
    except OSError:
        return False
    return True


def _waechter():
    letzte_sicherung = 0
    letzte_liste = 0
    while True:
        try:
            eingelesen = eingang_einlesen()
        except Exception as e:  # noqa: BLE001
            eingelesen = 0
            print("Eingang:", e)
        if eingelesen or time.time() - letzte_liste > 120:  # Nachdruck-Liste: nach neuen Belegen und sonst alle 2 Minuten
            try:
                nachdruck_aktualisieren()
            except Exception as e:  # noqa: BLE001
                print("Nachdruck:", e)
            letzte_liste = time.time()
        if time.time() - letzte_sicherung > 3600:  # beim Start und danach stuendlich
            backup_nach_z()
            letzte_sicherung = time.time()
        time.sleep(10)


def ist_kontoauszug(text):
    """Kontoauszug einer Bank als PDF ('Kontoauszug 9/2026' ... 'Kontostand am ...')."""
    return bool(re.search(r"Kontoauszug\s+\d{1,2}/\d{4}", text[:1500]) and re.search(r"Kontostand am", text[:4000]))


def kontoauszuege_aus_belegen_entfernen():
    """Fruehere Kontoauszug-PDFs, die als Beleg abgelegt wurden: aus der Belegliste nehmen (Datei bleibt in data/kontoauszuege)."""
    n = 0
    for r in db().execute("SELECT id, datei FROM rechnungen WHERE datei IS NOT NULL AND (notiz LIKE '%Auszug%' OR notiz LIKE 'Konto%') "
                          "AND belegart NOT IN ('Kassenbuch','Monatsjournal Kasse')").fetchall():
        pfad = BELEGE / r["datei"]
        if pfad.exists() and pfad.suffix.lower() == ".pdf" and ist_kontoauszug(pdf_text(pfad, max_seiten=None)):
            (DATA / "kontoauszuege").mkdir(exist_ok=True)
            shutil.move(str(pfad), str(DATA / "kontoauszuege" / f"{datetime.now():%Y%m%d-%H%M%S}_{r['id']}_{secure_filename(pfad.name)}"))
            db().execute("DELETE FROM rechnungen WHERE id=?", (r["id"],))
            n += 1
    db().commit()
    return n


@app.route("/eingang/neu-pruefen", methods=["POST"])
def neu_pruefen():
    """Wendet Regeln, Lieferantenliste und Betragserkennung erneut auf noch unfertige Belege an."""
    entfernt = kontoauszuege_aus_belegen_entfernen()
    if entfernt:
        flash(f"{entfernt} Kontoauszug-PDF(s) aus den Belegen genommen (nur Datenquelle).")
    cfg = settings()
    regeln = regeln_parsen(cfg["regeln"])
    liste = lieferanten_suchliste(cfg)
    n = 0
    for r in db().execute("SELECT * FROM rechnungen WHERE datei IS NOT NULL AND "
                          "(belegart=? OR (belegart=? AND (brutto=0 OR konto='' OR konto IS NULL)) OR "
                          "(belegart IN (?,?,?) AND (brutto=0 OR lieferant=belegart)) OR lieferant LIKE 'Joachim Bl%chle%' OR "
                          "(belegart=? AND (rechnungsnr GLOB '[12][09][0-9][0-9]' OR rechnungsnr GLOB '[12][09][0-9][0-9]-')))",
                          (UNKLAR, EINGANG) + AUSGANG_RECHNUNGEN + (EINGANG,)).fetchall():  # letzte Zeile: abgeschnittene Nummer '2026-'
        pfad = BELEGE / r["datei"]
        if not pfad.exists():
            continue
        text = pdf_text(pfad)
        ex = lese_erechnung(pfad)
        art = r["belegart"]
        lief = r["lieferant"]
        if art != "Primanota" and text.lstrip().upper().startswith("PRIMANOTA"):  # Buchungsliste der Kasse, keine Rechnung
            db().execute("UPDATE rechnungen SET belegart='Primanota', lieferant='Primanota', rechnungsnr='', brutto=0 WHERE id=?",
                         (r["id"],))
            n += 1
            continue
        eigene = (lief or "").startswith("Joachim Bl")  # Eigene Firma als Gegenueber = falsch eingeordnet
        if art in ("Rechnungsausgang Service", "Rechnungsausgang Verkauf") and not re.fullmatch(r"26[13]\d{4}", r["rechnungsnr"] or ""):
            eigene = True  # keine eigene 7-stellige Nummer (261xxxx/263xxxx) = eher Eingangsrechnung eines Lieferanten
        if eigene:
            art, lief = UNKLAR, ""
        if art == UNKLAR:
            art = klassifiziere(text + ("\n" + ex["nr"] if ex else ""), Path(r["notiz"] or "").stem, regeln)
            if art in (UNKLAR, EINGANG):
                lief = finde_lieferant(text + ("\n" + ex["verkaeufer"] if ex else ""),
                                       Path(r["notiz"] or "").stem, liste)
                if lief:
                    art = EINGANG
            lief = lief or art
        brutto, satz, notiz = r["brutto"], r["mwst_satz"], r["notiz"] or ""
        if eigene and art != r["belegart"]:
            brutto = 0
        if art == EINGANG and not brutto:
            b, sz = finde_betrag(text)
            if b:
                brutto, satz = b, sz
                notiz += " | Betrag automatisch gelesen - bitte pruefen"
        if art in AUSGANG_RECHNUNGEN and not brutto:
            b = finde_endsumme(text)
            if b is not None:
                brutto, satz = b, finde_ausgang_satz(text)
        if art == WG_GUTSCHRIFT and not brutto:
            b, sz = finde_betrag(text)
            if b:
                brutto, satz = abs(b), sz
        alt_nr = r["rechnungsnr"] if re.search(r"\d", r["rechnungsnr"] or "") and not re.fullmatch(
            r"(19|20)\d{2}-?", r["rechnungsnr"] or "") else ""  # nur eine Jahreszahl ist keine Rechnungsnummer
        nr = alt_nr or (ex["nr"] if ex and ex["nr"] else finde_nummer(text))
        if ex:
            if art in (EINGANG,) + AUSGANG_RECHNUNGEN and not r["brutto"] and ex["brutto"] is not None:
                brutto, satz = ex["brutto"], ex["satz"]
                if art == EINGANG:
                    notiz = notiz.replace(" | Betrag automatisch gelesen - bitte pruefen", "")
                    notiz += " | E-Rechnung (XML) gelesen"
            if art in AUSGANG_RECHNUNGEN and ex["kaeufer"] and lief in (r["belegart"], art, UNKLAR, ""):
                lief = ex["kaeufer"]
            elif art == EINGANG and lief in (UNKLAR, "") and ex["verkaeufer"]:
                lief = ex["verkaeufer"]
        kat, konto = r["kategorie"], r["konto"] or ""
        if art == EINGANG:
            if kat == "Sonstiges":
                kat = lieferant_kategorie(cfg, lief)
            konto = konto or KATEGORIEN[kat]
        if (art, lief, brutto, nr, kat, konto) != (r["belegart"], r["lieferant"], r["brutto"],
                                                   r["rechnungsnr"], r["kategorie"], r["konto"] or ""):
            db().execute("UPDATE rechnungen SET belegart=?, lieferant=?, brutto=?, mwst_satz=?, notiz=?, "
                         "rechnungsnr=?, kategorie=?, konto=? WHERE id=?",
                         (art, lief, brutto, satz, notiz, nr, kat, konto, r["id"]))
            n += 1
    db().commit()
    flash(f"{n} Belege neu zugeordnet bzw. mit Betrag versehen." if n else "Nichts zu aktualisieren.")
    return redirect(url_for("index"))


@app.route("/eingang/jetzt", methods=["POST"])
def eingang_jetzt():
    n = eingang_einlesen()
    neu_pruefen()  # unfertige Belege erneut zuordnen
    zahlungen_synchronisieren()
    flash(f"{n} neue Dateien eingelesen, Abgleich aktualisiert." if n else "Keine neuen Dateien - Abgleich aktualisiert.")
    return redirect(url_for("index"))


# ---------------------------------------------------------------- Abgleich Rechnungsausgangsliste
NUMMERNKREISE = ("261", "263")
LISTE_RE = re.compile(r"^(\d+)\n((?:[^\n]*\n){1,3}?)(\d{7})\n(\d{2}\.\d{2}\.\d{4})\n(-?\d+\.\d{2})\n(-?\d+\.\d{2})$",
                      re.M)


def kasse_zahl(t):
    """Kassenformat '2.499.00' / '1298.90' (Punkt auch als Tausender) -> float."""
    neg = t.strip().startswith("-")
    ziffern = re.sub(r"\D", "", t)
    return (-1 if neg else 1) * int(ziffern) / 100


def ebay_abrechnung(text):
    """eBay-Abrechnungsbericht: dict(schluss, bis) oder None. Der Schlussbetrag ist der Betrag, der auf dem Konto gutgeschrieben
    wird (der Anfangsbetrag ist der Rest des Vormonats und wurde schon ausgezahlt)."""
    if "Abrechnungsbericht" not in text:
        return None
    m = re.search(r"Schlussbetrag[^\n]*\n\s*(-?)\s*€\s*(-?)\s*(\d[\d.]*,\d{2})", text)
    if not m:
        return None
    wert = _betrag_de(m.group(3))
    if wert is None:
        return None
    z = re.search(r"Zeitraum:[^\n]*?-\s*(\d{1,2})[./](\d{1,2})[./](\d{2,4})", text)
    bis = ""
    if z:
        a, b, j = int(z.group(1)), int(z.group(2)), int(z.group(3))
        j += 2000 if j < 100 else 0
        tag, mon = (a, b) if "." in z.group(0) else (b, a)  # '30.11.26' (deutsch) oder '10/31/26' (US)
        bis = f"{j:04d}-{mon:02d}-{tag:02d}"
    return dict(schluss=-wert if (m.group(1) or m.group(2)) else wert, bis=bis)


def ist_storno(text):
    """Stornorechnung: gleiche Rechnungsnummer wie das Original, nur die Ueberschrift ist 'STORNORECHNUNG'."""
    return bool(re.search(r"STORNO\s?RECHNUNG", text[:3000], re.I))


def finde_endsumme(text):
    eb = ebay_abrechnung(text)
    if eb:
        return eb["schluss"]
    m = re.search(r"Endsumme(?:\s*\([^)\n]*\))?:?\s*(-?\d[\d.]*)(?!\d)", text)  # Eurozeichen fehlt oder kommt als \x80
    if m:
        return kasse_zahl(m.group(1))
    b, _ = finde_betrag(text)
    return b


def finde_ausgang_satz(text):
    """MwSt-Satz aus Kassenrechnung ('MwSt.: 19% = 399.00 EUR, Netto ...'); sonst 19."""
    m = re.search(r"MwSt\.?:?\s*(\d{1,2})\s*%", text)
    return float(m.group(1)) if m and m.group(1) in ("19", "7", "0") else 19.0


def parse_ausgangsliste(text):
    out = []
    for kd, name, nr, dat, offen, betrag in LISTE_RE.findall(text):
        t, m_, j = dat.split(".")
        out.append(dict(kd=kd, name=" ".join(name.split()), nr=nr, datum=f"{j}-{m_}-{t}",
                        offen=float(offen), betrag=float(betrag)))
    return out


def nummern_bereiche(nummern):
    """[2610199, 2610200, 2610202] -> '2610199–2610200, 2610202'"""
    nummern = sorted(int(n) for n in nummern)
    teile, start, prev = [], None, None
    for n in nummern + [None]:
        if start is None:
            start = prev = n
        elif n is not None and n == prev + 1:
            prev = n
        else:
            teile.append(str(start) if start == prev else f"{start}\u2013{prev}")
            start = prev = n
    return ", ".join(teile)


def parse_zeitraum(text):
    """'vom: 01.10.2026 bis: 31.10.2026' -> ('2026-10-01', '2026-10-31') oder None."""
    m = re.search(r"vom:?\s*(\d{2})\.(\d{2})\.(\d{4})\s*bis:?\s*(\d{2})\.(\d{2})\.(\d{4})", text, re.I)
    if not m:
        return None
    t1, m1, j1, t2, m2, j2 = m.groups()
    return f"{j1}-{m1}-{t1}", f"{j2}-{m2}-{t2}"


def listen_laden():
    """Alle abgelegten Rechnungsausgangslisten, aelteste zuerst (nach Zeitraum-Ende)."""
    out = []
    for l in db().execute("SELECT id, datum, notiz, datei FROM rechnungen WHERE belegart='Rechnungsausgangliste' "
                          "AND datei IS NOT NULL ORDER BY id"):
        pfad = BELEGE / l["datei"]
        if not (pfad.exists() and pfad.suffix.lower() == ".pdf"):
            continue
        text = pdf_text(pfad, max_seiten=None)
        von, bis = parse_zeitraum(text) or (l["datum"], l["datum"])
        eint = {e["nr"]: e for e in parse_ausgangsliste(text)}
        t1, m1, j1 = von[8:], von[5:7], von[:4]
        t2, m2, j2 = bis[8:], bis[5:7], bis[:4]
        out.append(dict(id=l["id"], notiz=l["notiz"], von=von, bis=bis, eintraege=eint,
                        label=f"{t1}.{m1}. \u2013 {t2}.{m2}.{j2}  ({len(eint)} Rechnungen, {l['notiz']})"))
    out.sort(key=lambda x: (x["bis"], x["id"]))
    return out


def liste_waehlen(listen, param):
    """param: 'alle' | Listen-ID | leer/'neueste'. Gibt (Eintraege-Dict, gewaehlte Listen) zurueck."""
    if param == "alle":
        auswahl = listen
    elif param and param != "neueste":
        auswahl = [l for l in listen if str(l["id"]) == param]
    else:
        auswahl = listen[-1:]
    eintraege = {}
    for l in auswahl:
        eintraege.update(l["eintraege"])
    return eintraege, auswahl


def quittiert_laden():
    """{Rechnungsnummer: {bem, am}} - im Abgleich per 'OK geben' bestaetigte Abweichungen."""
    return {r["rechnungsnr"]: dict(bem=r["bemerkung"] or "", am=r["am"])
            for r in db().execute("SELECT rechnungsnr, bemerkung, am FROM quittiert")}


def fehlende_ausgangsrechnungen(param=None):
    """Eintraege der gewaehlten Liste (Standard: neueste) mit Nummernkreis 261/263, zu denen keine PDF vorliegt."""
    listen = listen_laden()
    zahlungen_synchronisieren()  # Zahlstatus (Kassenbuch/Kontoauszug) bei der Gelegenheit aktuell halten
    eintraege, _ = liste_waehlen(listen, param)
    vorhanden = {r[0] for r in db().execute("SELECT rechnungsnr FROM rechnungen WHERE datei IS NOT NULL "
                                            "AND rechnungsnr<>'' AND belegart NOT IN ('Rechnungsausgangliste','Primanota','Kassenbuch','Monatsjournal Kasse')")}
    quitt = quittiert_laden()
    return [e for nr, e in sorted(eintraege.items())
            if nr.startswith(NUMMERNKREISE) and nr not in vorhanden and nr not in quitt], len(eintraege)


@app.route("/abgleich/fehlt.csv")
def fehlt_csv():
    fehlt, _ = fehlende_ausgangsrechnungen(request.args.get("liste"))
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\r\n")
    w.writerow(["Rg.-Nr.", "Rg.-Datum", "Kd.-Nr.", "Kunde", "Betrag", "Nummernkreis"])
    for e in fehlt:
        w.writerow([e["nr"], e["datum"], e["kd"], e["name"], f"{e['betrag']:.2f}".replace(".", ","), e["nr"][:3]])
    return send_file(io.BytesIO(("\ufeff" + out.getvalue()).encode("utf-8")), mimetype="text/csv",
                     as_attachment=True, download_name=f"Fehlende_Ausgangsrechnungen_{date.today():%Y%m%d}.csv")


ABGLEICH = """
<form method=get class=card style="display:flex;gap:12px;align-items:end;flex-wrap:wrap">
 <div><label>Rechnungsausgangsliste</label><select name=liste>
  <option value="neueste" {{'selected' if liste=='neueste'}}>neueste Liste (Standard)</option>
  {% for l in listen|reverse %}<option value="{{l.id}}" {{'selected' if liste==l.id|string}}>{{l.label}}</option>{% endfor %}
  <option value="alle" {{'selected' if liste=='alle'}}>alle Listen zusammen</option></select></div>
 <label style="display:flex;gap:6px;align-items:center;margin:0 0 8px"><input type=checkbox name=alle value=1 {{'checked' if alle}}> alle Zeilen zeigen</label>
 <button>Abgleichen</button></form>
{% if not eintraege %}<div class=card>Keine Rechnungsausgangsliste gefunden oder nicht lesbar. Lege sie unter
 <a href="{{url_for('monat')}}">Monatsunterlagen</a> ab bzw. in den Eingangsordner.</div>{% else %}
<div class=card><h2>Fehlt noch</h2>
<p style="margin:0 0 8px"><small>Abgleich gegen: <b>{{gewaehlt_label}}</b> &middot; „Bezahlt“ kommt nur aus
 Kassenbuch und Kontoauszug (<a href="{{url_for('zahlungen_seite')}}">Zahlungen</a>), nicht aus der Liste.</small></p>
{% if fehlt_gesamt %}
{% for k in kreise if k.fehlt %}<p style="margin:6px 0"><b>{{k.kreis}}xxxx {{k.name}}:</b> {{k.fehlt}} von {{k.n}} Rechnungen fehlen
 ({{'%.2f'|format(k.fehlt_summe)|replace('.',',')}} &euro;)<br><span style="font-family:monospace">{{k.fehlt_bereiche}}</span></p>{% endfor %}
<p><a class=btn href="{{url_for('fehlt_csv',liste=liste)}}">Fehlende als CSV (zum Nachdrucken)</a></p>
{% else %}<p style="color:#047857;font-weight:700">&#10003; Alle Rechnungen der Liste sind vorhanden.</p>{% endif %}</div>
{% if verlauf|length>1 %}<div class=card><h2>Verlauf je Liste</h2>
<table><tr><th>Liste</th><th class=r>Rechnungen</th><th class=r>davon fehlen</th><th></th></tr>
{% for v in verlauf %}<tr><td>{{v.label}}</td><td class=r>{{v.n}}</td>
<td class=r {{'style="color:#b91c1c;font-weight:700"'|safe if v.fehlt else 'style="color:#047857"'|safe}}>{{v.fehlt if v.fehlt else '✓ 0'}}</td>
<td><a href="{{url_for('abgleich',liste=v.id)}}">anzeigen</a></td></tr>{% endfor %}</table></div>{% endif %}
<div class=card><h2>Zusammenfassung</h2>
<table><tr><th>Nummernkreis</th><th class=r>Rechnungen</th><th class=r>Summe</th><th class=r>PDF vorhanden</th>
<th class=r>PDF fehlt</th><th class=r>Betrag weicht ab</th><th class=r>Bezahlt (Kasse/Konto)</th><th>Lücken in der Nummernfolge</th></tr>
{% for k in kreise %}<tr><td><b>{{k.kreis}}</b>xxxx {{k.name}}</td><td class=r>{{k.n}}{% if k.neu %}<br><small>davon {{k.neu}} neuer als die Liste</small>{% endif %}</td>
<td class=r>{{'%.2f'|format(k.summe)|replace('.',',')}}</td><td class=r>{{k.mit}}</td>
<td class=r {{'style="color:#b91c1c;font-weight:700"'|safe if k.fehlt}}>{{k.fehlt}}</td>
<td class=r {{'style="color:#b91c1c;font-weight:700"'|safe if k.abw}}>{{k.abw}}</td>
<td class=r>{{k.bez_n}} von {{k.n}}{% if k.unbez_n %}<br><small>{{k.unbez_n}} unbezahlt ({{'%.2f'|format(k.unbez_summe)|replace('.',',')}} &euro;)</small>{% endif %}</td>
<td>{% if k.luecken %}{{k.luecken|length}}: {{k.luecken[:12]|join(', ')}}{{' …' if k.luecken|length>12}}{% else %}keine{% endif %}</td></tr>{% endfor %}
</table><small>Zeitraum der Liste(n): {{von}} bis {{bis}}. Rechnungen danach werden anhand der PDFs mitgeführt (die Liste kommt erst zum Monatsende). Lücken können stornierte oder nicht gedruckte Nummern sein.</small></div>
<div class=card><h2>{{'Alle Rechnungen' if alle else 'Abweichungen'}} ({{zeilen|length}})</h2>
<table><tr><th>Rg.-Nr.</th><th>Datum</th><th>Kunde</th><th class=r>Betrag Liste</th><th>Zahlung</th><th class=r>Betrag PDF</th><th>Ergebnis</th><th></th></tr>
{% for z in zeilen %}<tr><td>{{z.nr}}</td><td>{{z.datum}}</td><td>{{z.name}}</td>
<td class=r>{{'%.2f'|format(z.betrag)|replace('.',',')}}</td>
<td class="z-{{z.zahl_klasse}}">{{z.zahl}}</td>
<td class=r>{{('%.2f'|format(z.pdf_betrag)|replace('.',',')) if z.pdf_betrag is not none else '–'}}</td>
<td style="color:{{z.farbe}};font-weight:600">{{z.text}}{% if z.rid %} &middot; <a href="{{url_for('beleg',rid=z.rid)}}" target=_blank>PDF</a>{% endif %}</td>
<td>{% if z.bestaetigt %}<form method=post action="{{url_for('abgleich_ok')}}"><input type=hidden name=nr value="{{z.nr}}"><input type=hidden name=aufheben value=1><input type=hidden name=zurueck value="{{zurueck}}"><button class=sek>Bestätigung aufheben</button></form>
{% elif not z.ok %}<form method=post action="{{url_for('abgleich_ok')}}" style="display:flex;gap:6px;align-items:center"><input type=hidden name=nr value="{{z.nr}}"><input type=hidden name=zurueck value="{{zurueck}}"><input name=bemerkung placeholder="Bemerkung (optional)" style="width:170px;padding:4px"><button>OK geben</button></form>{% endif %}</td></tr>
{% else %}<tr><td colspan=8>Keine Abweichungen &ndash; alles passt.</td></tr>{% endfor %}</table></div>
{% if extra %}<div class=card><h2>PDFs ohne Eintrag in der Liste ({{extra|length}})</h2>
{% if extra_neu %}<p><small>{{extra_neu}} davon sind <b>neuer als die Liste</b> (nach dem {{bis[8:]}}.{{bis[5:7]}}.{{bis[:4]}}). Lade eine neuere Rechnungsausgangsliste hoch, dann werden sie abgeglichen.</small></p>{% endif %}
<table><tr><th>Rg.-Nr.</th><th>Datum</th><th>Belegart</th><th>PDF</th><th></th></tr>
{% for r in extra %}<tr><td>{{r.rechnungsnr}}</td><td>{{r.datum}}</td><td>{{r.belegart}}</td>
<td><a href="{{url_for('beleg',rid=r.id)}}" target=_blank>öffnen</a> &middot; <a href="{{url_for('bearbeiten',rid=r.id)}}">bearbeiten</a></td>
<td>{% if r.datum > bis %}<small style="color:#b45309">neuer als die Liste</small>{% else %}<small style="color:#b91c1c">fehlt in der Liste</small>{% endif %}</td></tr>{% endfor %}</table></div>{% endif %}
{% if falsch %}<div class=card><h2>Belegart passt nicht zum Nummernkreis ({{falsch|length}})</h2>
<table><tr><th>Rg.-Nr.</th><th>aktuell</th><th>erwartet</th><th></th></tr>
{% for r,soll in falsch %}<tr><td>{{r.rechnungsnr}}</td><td>{{r.belegart}}</td><td>{{soll}}</td>
<td><a href="{{url_for('bearbeiten',rid=r.id)}}">bearbeiten</a></td></tr>{% endfor %}</table></div>{% endif %}
{% endif %}"""

KREIS_ART = {"261": "Rechnungsausgang Verkauf", "263": "Rechnungsausgang Service"}


@app.route("/abgleich/ok", methods=["POST"])
def abgleich_ok():
    """Bestaetigt eine Abweichung im Abgleich ('OK geben') bzw. nimmt die Bestaetigung zurueck."""
    nr = request.form.get("nr", "").strip()
    if nr:
        if request.form.get("aufheben"):
            db().execute("DELETE FROM quittiert WHERE rechnungsnr=?", (nr,))
        else:
            db().execute("INSERT OR REPLACE INTO quittiert(rechnungsnr,bemerkung,am) VALUES(?,?,?)",
                         (nr, request.form.get("bemerkung", "").strip(), date.today().isoformat()))
        db().commit()
    ziel = request.form.get("zurueck", "")
    return redirect(ziel if ziel.startswith("/abgleich") else url_for("abgleich"))


@app.route("/abgleich")
def abgleich():
    zahlungen_synchronisieren()
    quitt = quittiert_laden()
    liste = request.args.get("liste") or "neueste"
    alle = bool(request.args.get("alle"))
    listen = listen_laden()
    eintraege, gewaehlt = liste_waehlen(listen, liste)
    vorhanden_nr = {r[0] for r in db().execute("SELECT rechnungsnr FROM rechnungen WHERE datei IS NOT NULL "
                                               "AND rechnungsnr<>'' AND belegart NOT IN ('Rechnungsausgangliste','Primanota','Kassenbuch','Monatsjournal Kasse')")}
    verlauf = [dict(id=l["id"], label=l["label"].split("  (")[0], n=len(l["eintraege"]),
                    fehlt=sum(1 for nr in l["eintraege"] if nr.startswith(NUMMERNKREISE) and nr not in vorhanden_nr
                              and nr not in quitt))
               for l in reversed(listen)]
    page_ctx = dict(listen=listen, liste=liste, alle=alle, eintraege=eintraege, verlauf=verlauf,
                    gewaehlt_label=" + ".join(l["label"].split("  (")[0] for l in gewaehlt) or "–",
                    kreise=[], zeilen=[], extra=[], extra_neu=0, falsch=[], von="", bis="", fehlt_gesamt=0,
                    zurueck=request.full_path.rstrip("?"))
    if not eintraege:
        return page(ABGLEICH, **page_ctx)

    # abgelegte Rechnungen nach Nummer
    pdfs = {}
    for r in db().execute("SELECT * FROM rechnungen WHERE rechnungsnr<>'' AND datei IS NOT NULL "
                          "AND belegart NOT IN ('Rechnungsausgangliste','Primanota','Kassenbuch','Monatsjournal Kasse')"):
        pdfs.setdefault(r["rechnungsnr"], r)

    daten = sorted(e["datum"] for e in eintraege.values())  # Zeitraum der Liste(n)
    liste_nr = set(eintraege)  # Nummern, die wirklich in der Liste stehen
    eintraege = dict(eintraege)
    for nr, r in pdfs.items():  # Rechnungen nach dem Listenende: Liste ist noch nicht aktuell, Abgleich laeuft trotzdem
        if len(nr) == 7 and nr.startswith(NUMMERNKREISE) and nr not in eintraege and r["datum"] > daten[-1]:
            eintraege[nr] = dict(kd="", name=r["lieferant"], nr=nr, datum=r["datum"], offen=0.0,
                                 betrag=abs(r["brutto"] or 0), neu=True)

    pay = zahlungsstand()

    def ist_bezahlt(e):  # bezahlt = Zahlung nachgewiesen; eine bestaetigte 0,00-Rechnung braucht keine Zahlung
        return _bezahlt(pay.get(e["nr"]), e["betrag"]) or (e["betrag"] == 0 and e["nr"] in quitt)

    zeilen, kreise = [], []
    for kreis in NUMMERNKREISE:
        mine = [e for e in eintraege.values() if e["nr"].startswith(kreis)]
        nummern = sorted(int(e["nr"]) for e in mine)
        luecken = [n for n in range(nummern[0], nummern[-1] + 1) if n not in set(nummern)] if nummern else []
        mit = fehlt = abw = 0
        for e in sorted(mine, key=lambda x: x["nr"]):
            r = pdfs.get(e["nr"])
            z = dict(e, rid=None, pdf_betrag=None)
            if not r:
                fehlt += e["nr"] not in quitt
                z.update(text="PDF fehlt", farbe="#b91c1c")
            else:
                mit += 1
                z["rid"] = r["id"]
                pfad = BELEGE / r["datei"]
                pb = r["brutto"] if r["brutto"] else (
                    finde_endsumme(pdf_text(pfad)) if pfad.suffix.lower() == ".pdf" else None)
                z["pdf_betrag"] = pb
                if pb is None:
                    z.update(text="PDF da, Betrag nicht lesbar", farbe="#6b7178")
                elif abs(pb - e["betrag"]) > 0.01:
                    abw += e["nr"] not in quitt
                    z.update(text=f"Betrag weicht ab ({pb - e['betrag']:+.2f})".replace(".", ","), farbe="#b91c1c")
                elif e["betrag"] == 0:
                    z.update(text="Betrag 0,00 – bitte prüfen", farbe="#b45309")
                else:
                    z.update(text="OK", farbe="#047857")
            z["ok"] = z["text"] == "OK"
            if e.get("neu"):  # nur das PDF, noch nicht in der Rechnungsausgangsliste (kommt zum Monatsende)
                z.update(text="noch nicht in der Liste", farbe="#6b7178", ok=True)
            z["bestaetigt"] = False
            if not z["ok"] and e["nr"] in quitt:
                q = quitt[e["nr"]]
                z.update(text=f"OK bestätigt {_dm(q['am'])}" + (f": {q['bem']}" if q["bem"] else ""),
                         farbe="#047857", ok=True, bestaetigt=True)
            p = pay.get(e["nr"])
            if e["betrag"] == 0 and e["nr"] in quitt and not p:
                z.update(zahl="bezahlt (ohne Zahlung, bestätigt)", zahl_klasse="bezahlt")
            elif _bezahlt(p, e["betrag"]):
                z.update(zahl=f"bezahlt ({p['arten'] or p['quellen']} {_dm(p['am'])})", zahl_klasse="bezahlt")
            elif p:
                z.update(zahl=f"teilweise ({p['summe']:.2f} €)".replace(".", ","), zahl_klasse="teilweise")
            else:
                z.update(zahl="offen", zahl_klasse="offen")
            zeilen.append(z)
        fe = [e for e in mine if e["nr"] not in pdfs and e["nr"] not in quitt]
        kreise.append(dict(kreis=kreis, name=KREIS_ART[kreis].replace("Rechnungsausgang ", ""), n=len(mine),
                           neu=sum(1 for e in mine if e.get("neu")),
                           summe=sum(e["betrag"] for e in mine), mit=mit, fehlt=fehlt, abw=abw, luecken=luecken,
                           fehlt_summe=sum(e["betrag"] for e in fe),
                           bez_n=sum(1 for e in mine if ist_bezahlt(e)),
                           unbez_n=sum(1 for e in mine if not ist_bezahlt(e)),
                           unbez_summe=sum(e["betrag"] for e in mine if not ist_bezahlt(e)),
                           fehlt_bereiche=nummern_bereiche([e["nr"] for e in fe]) if fe else ""))
    page_ctx["kreise"] = kreise
    page_ctx["fehlt_gesamt"] = sum(k["fehlt"] for k in kreise)
    page_ctx["zeilen"] = zeilen if alle else [z for z in zeilen if not z["ok"]]
    page_ctx["von"], page_ctx["bis"] = daten[0], daten[-1]

    # PDFs im Zeitraum der Liste, die in der Liste fehlen / falsche Belegart
    for nr, r in sorted(pdfs.items()):
        kreis = next((k for k in NUMMERNKREISE if nr.startswith(k) and len(nr) == 7), None)
        if not kreis:
            continue
        if nr not in liste_nr and r["datum"] >= daten[0]:  # auch Rechnungen nach dem Listenende (Liste kommt erst zum Monatsende)
            page_ctx["extra"].append(r)
        if r["belegart"] != KREIS_ART[kreis]:
            page_ctx["falsch"].append((r, KREIS_ART[kreis]))
    page_ctx["extra_neu"] = sum(1 for r in page_ctx["extra"] if r["datum"] > page_ctx["bis"])
    return page(ABGLEICH, **page_ctx)


# ---------------------------------------------------------------- Zahlungen (Kassenbuch / Kontoauszug)
KASSE_RE = re.compile(r"(\d{7})\nZlg\.-Rg\.:\s*(.*?)\s*\n(-?[\d.]+) ?€\n(\d{2}:\d{2}:\d{2})\n[^\n]*\nRg\.-Nr\.:\s*(\d{7})")


def _dm(iso):
    return f"{iso[8:10]}.{iso[5:7]}." if iso and len(iso) >= 10 else ""


def kassen_abschnitte(text):
    """Teilt einen Kassenausdruck nach Kassentagen: Samstag und Montag stehen oft zusammen in einem PDF."""
    tage, datum = {}, None
    for teil in re.split(r"(?m)^(?=KASSEN(?:BUCH|JOURNAL) Kasse)", text):
        m = re.search(r"Datum:\s*(\d{2})\.(\d{2})\.(\d{4})", teil)
        if m:
            datum = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
        if datum:
            tage[datum] = tage.get(datum, "") + teil
    return sorted(tage.items())


def kassenbuch_zeilen(text):
    """Zahlungszeilen eines Kassenbuch-Ausdrucks: 'Zlg.-Rg.: Name  Betrag  Uhrzeit' + 'Rg.-Nr.: 2630957'."""
    m = re.search(r"Datum:\s*(\d{2})\.(\d{2})\.(\d{4})", text)
    if not m:
        return []
    datum = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    return [dict(datum=datum, beleg=b, name=n, betrag=kasse_zahl(bt), zeit=z, rechnungsnr=rg)
            for b, n, bt, z, rg in KASSE_RE.findall(text)]


def kassenjournal_summen(text):
    """Kassenjournal ('Tagessumme:' + Scheck/Bar/Credit) -> dict(datum, scheck, bar, credit). Sonst nur das Datum, Summen 0.
    Die Credit-Summe des Journals (Verkaeufe an der Kasse) kommt zu den Karten-Zahlungen im Kassenbuch dazu."""
    m = re.search(r"Datum:\s*(\d{2})\.(\d{2})\.(\d{4})", text)
    if not m:
        return None
    out = dict(datum=f"{m.group(3)}-{m.group(2)}-{m.group(1)}", scheck=0.0, bar=0.0, credit=0.0)
    ts = re.findall(r"Tagessumme:\s*\n([^\n]*)\n\s*\n([^\n]*)\n([^\n]*)\n([^\n]*)", text)
    if ts:
        def zahl(t):
            return int(re.sub(r"\D", "", t) or 0) / 100
        out["scheck"], out["bar"], out["credit"] = (zahl(x) for x in ts[-1][1:4])
    return out


def kassenbuch_zahlarten(pfad):
    """{Beleg-Nr: 'Bar'|'Karte'|'Scheck'} - nach der Spalte (Scheck/Bar/Credit), in der der Betrag steht."""
    try:
        reader = PdfReader(str(pfad))
    except Exception:  # noqa: BLE001
        return {}
    items = []
    for i, pg in enumerate(reader.pages):
        def besuch(text, cm, tm, fd, fs, i=i):
            t = text.strip()
            if t:
                items.append((i, round(tm[5]), round(tm[4]), t))
        try:
            pg.extract_text(visitor_text=besuch)
        except Exception:  # noqa: BLE001
            return {}
    zeilen = {}
    for seite, y, x, t in items:
        zeilen.setdefault((seite, y), []).append((x, t))
    betrag_re = re.compile(r"-?[\d.]+ ?€$")
    # Spaltenanker aus der Summenzeile (mindestens 4 Betraege in einer Zeile: Scheck, Bar, Credit, Ausgaben)
    anker = None
    for key in sorted(zeilen, key=lambda k: (k[0], -k[1])):
        xs = sorted(x for x, t in zeilen[key] if betrag_re.match(t))
        if len(xs) >= 4:
            anker = xs[:3]
            break
    anker = anker or [9907, 11153, 13153]
    namen = ("Scheck", "Bar", "Karte")
    out = {}
    for key, zl in zeilen.items():
        beleg = next((t for x, t in zl if re.fullmatch(r"\d{7}", t) and x < 2500), None)
        betrag = next((x for x, t in zl if betrag_re.match(t) and x < 14000), None)
        if beleg and betrag is not None and any(t.startswith("Zlg.-Rg.") for x, t in zl):
            out[beleg] = namen[min(range(3), key=lambda k: abs(anker[k] - betrag))]
    return out


def _datum_iso(t):
    t = (t or "").strip()
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{2}|\d{4})", t)
    if m:
        j = m.group(3) if len(m.group(3)) == 4 else "20" + m.group(3)
        return f"{j}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    return t[:10] if re.match(r"\d{4}-\d{2}-\d{2}", t) else ""


def _betrag_de(t):
    t = (t or "").strip().replace("\u00a0", "").replace(" ", "")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def parse_kontoauszug(daten, dateiname):
    """Liest Bankbuchungen aus CSV (Sparkasse CSV-CAMT & aehnliche) oder CAMT.053-XML."""
    out = []
    if daten.lstrip()[:5] in (b"<?xml", b"<Docu") or dateiname.lower().endswith((".xml", ".camt")):
        root = ET.fromstring(daten)
        for ntry in root.iter():
            if _lokal(ntry.tag) != "Ntry":
                continue
            betrag = _num(_txt(ntry, "Amt"))
            if betrag is None:
                continue
            if _txt(ntry, "CdtDbtInd") == "DBIT":
                betrag = -betrag
            datum = _txt(ntry, "BookgDt", "Dt") or _txt(ntry, "BookgDt", "DtTm")[:10]
            zweck = " ".join((x.text or "").strip() for x in ntry.iter() if _lokal(x.tag) == "Ustrd")
            name = _txt(ntry, "RltdPties", "Dbtr", "Nm") if betrag > 0 else _txt(ntry, "RltdPties", "Cdtr", "Nm")
            out.append(dict(datum=datum[:10], betrag=betrag, name=name, zweck=zweck,
                            vorgemerkt=1 if "PDNG" in (_txt(ntry, "Sts") or "").upper() else 0))
        return out
    try:
        text = daten.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = daten.decode("latin-1")
    zeilen = text.splitlines()
    trenner = max(";\t,", key=lambda t: sum(z.count(t) for z in zeilen[:30]))
    rows = list(csv.reader(zeilen, delimiter=trenner))
    kopf_i = next((i for i, r in enumerate(rows)
                   if any("betrag" in c.lower() for c in r) and any(("buchungstag" in c.lower() or "datum" in c.lower()
                                                                      or "valuta" in c.lower()) for c in r)), None)
    if kopf_i is None:
        return []
    kopf = [c.strip().strip('"').lower() for c in rows[kopf_i]]

    def spalte(*namen, exakt=False):
        for n in namen:
            for i, c in enumerate(kopf):
                if (c == n) if exakt else (n in c):
                    return i
        return None

    i_dat = spalte("buchungstag", "buchungsdatum", "datum", "valuta")
    i_bet = spalte("betrag", exakt=True)
    if i_bet is None:
        i_bet = spalte("betrag")
    i_zw = spalte("verwendungszweck", "buchungstext")
    i_nm = spalte("beguenstigter", "begünstigter", "zahlungspflichtiger", "auftraggeber", "name")
    i_info = spalte("info", exakt=True)  # Sparkasse: 'Umsatz gebucht' / 'Umsatz vorgemerkt'
    for r in rows[kopf_i + 1:]:
        if not r or max(i_dat, i_bet) >= len(r):
            continue
        betrag, datum = _betrag_de(r[i_bet]), _datum_iso(r[i_dat])
        if betrag is None or not datum:
            continue
        out.append(dict(datum=datum, betrag=betrag, name=r[i_nm].strip() if i_nm is not None and i_nm < len(r) else "",
                        zweck=" ".join(r[i_zw].split()) if i_zw is not None and i_zw < len(r) else "",
                        vorgemerkt=1 if i_info is not None and i_info < len(r) and "vorgemerkt" in r[i_info].lower() else 0))
    return out


def skonto_prozent(text):
    """Skonto-Prozent aus dem Rechnungstext, z. B. 'SEPA-Lastschrift 14 TAGE, 3% SK.' oder '2 % Skonto'. 0 = keins."""
    for pat in (r"(\d{1,2}(?:[.,]\d+)?)\s*%\s*(?:SK\b|Skonto)", r"Skonto[^\n\d]{0,25}(\d{1,2}(?:[.,]\d+)?)\s*%"):
        m = re.search(pat, text, re.I)
        if m:
            v = float(m.group(1).replace(",", "."))
            if 0 < v <= 10:
                return v
    return 0.0


def skonto_frist(text):
    """'Zahlung: bis zum 25.11.2026 364,87 EUR ( 3,00% Skonto aus 376,15 EUR = 11,28 EUR)' -> (ISO-Datum, Zahlbetrag) oder ('', 0)."""
    m = re.search(r"bis\s+(?:zum\s+)?(\d{1,2})\.(\d{1,2})\.(\d{4})\s+(\d[\d.]*,\d{2})\s*EUR\s*\(\s*[\d,.]+\s*%\s*Skonto", text, re.I)
    if m:
        d = _iso_datum(m.group(1), m.group(2), m.group(3))
        if d:
            return d, _betrag_de(m.group(4)) or 0
    m = re.search(r"\(\s*bis\s+(\d{1,2})\.(\d{1,2})\.(\d{4})\s*\)\s*[\d,.]+\s*%\s*Skonto\s+(\d[\d.]*,\d{2})", text, re.I)  # Nivona: '(bis 11.12.2026) 3,00% Skonto 1.266,82EUR'
    if m:
        d = _iso_datum(m.group(1), m.group(2), m.group(3))
        if d:
            return d, _betrag_de(m.group(4)) or 0
    return "", 0


def skonto_info(text, datum):
    """(Prozent, Frist ISO, Zahlbetrag ausdruecklich genannt oder 0). Frist = ausdrueckliches Datum oder Rechnungsdatum + Tage
    ('Skonto 2,00 % mit einer Frist von 1 Tagen', 'SEPA-Lastschrift 14 TAGE, 3% SK.')."""
    pct = skonto_prozent(text)
    bis, zahl = skonto_frist(text)
    if pct and not bis:  # 'sofort faellig am 22.10.26 unter Abzug von 3 % Skonto 36,44 EUR' (Lastschrift am Faelligkeitstag)
        m = re.search(r"f[äa]llig am\s+(\d{1,2})\.(\d{1,2})\.(\d{2,4})[^\n]{0,40}Skonto", text, re.I)
        if m:
            j = int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0)
            bis = _iso_datum(m.group(1), m.group(2), j) or ""
    if pct and not bis and datum:
        for pat in (r"Skonto[^\n]{0,40}?(?:Frist von|innerhalb(?: von)?|binnen)\s+(\d{1,3})\s*Tag",
                    r"(\d{1,3})\s*TAGE?\b[^\n]{0,20}\d+[,.]?\d*\s*%\s*(?:SK|Skonto)",
                    r"innerhalb(?: von)?\s+(\d{1,3})\s*Tagen?[^\n]{0,60}Skonto",
                    r"Skonto[^\n]{0,60}innerhalb(?: von)?\s+(\d{1,3})\s*Tag"):
            m = re.search(pat, text, re.I)
            if m:
                try:
                    bis = (date.fromisoformat(datum) + timedelta(days=int(m.group(1)))).isoformat()
                except ValueError:
                    pass
                break
    return pct, bis, zahl


def skonto_zahlbetrag(r):
    """Zahlbetrag bei Skontoabzug: ausdruecklich auf der Rechnung genannt, sonst Brutto minus Skonto-Prozent."""
    if r["skonto_zahl"]:
        return r["skonto_zahl"]
    return round(abs(r["brutto"] or 0) * (1 - (r["skonto"] or 0) / 100), 2) if r["skonto"] and r["brutto"] else 0


def skonto_offen():
    """Offene Eingangsrechnungen mit noch laufender Skonto-Frist, nach Frist sortiert."""
    heute = date.today()
    out = []
    lastschrift = lieferanten_lastschrift(settings())
    for r in db().execute("SELECT * FROM rechnungen WHERE belegart=? AND COALESCE(zahlung,'offen')<>'bezahlt' AND skonto>0 "
                          "AND skonto_bis<>'' AND skonto_bis>=? AND brutto>0 AND COALESCE(lastschrift,0)=0 ORDER BY skonto_bis, id",
                          (EINGANG, heute.isoformat())):
        if r["lieferant"] in lastschrift:
            continue
        zahl = skonto_zahlbetrag(r)
        rest = (date.fromisoformat(r["skonto_bis"]) - heute).days
        out.append(dict(r, zahl=zahl, spart=round(r["brutto"] - zahl, 2), rest=rest,
                        bis=f'{r["skonto_bis"][8:]}.{r["skonto_bis"][5:7]}.{r["skonto_bis"][:4]}'))
    return out


def _sk_faktor(skonto):
    """Kleinster Zahlbetrag relativ zur Rechnung: Skonto der Rechnung (mit 0,5 % Spielraum), sonst allgemein 3,5 %."""
    return 1 - skonto / 100 - 0.005 if skonto else 0.965


def _norm(t):
    t = t.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return re.sub(r"[^a-z0-9]", "", t)


def _nr_im_text(nr, nt):
    """Rechnungsnummer (normalisiert) steht im normalisierten Bank-Text. Zu kurze Nummern und reine Jahreszahlen zaehlen nicht."""
    n = _norm(nr)
    return len(n) >= 5 and not re.fullmatch(r"(19|20)\d{2}", n) and n in nt


def _ausgang_fallback(text, betrag, ausg, kd_map):
    """Wenn keine Rechnungsnummer sauber im Text steht: (a) zusammengeschriebene Nummer ('261020913') nur mit
    passendem Betrag, (b) Kundennummer im Text + Betrag passt zu einer Rechnung (oder Summe von bis zu 4) dieses Kunden."""
    gesamt = abs(betrag)
    for nr, br in ausg.items():
        if nr in text and abs(abs(br) - gesamt) <= 0.01:
            return [(nr, abs(br))]
    for tok in re.findall(r"(?<!\d)\d{3,6}(?!\d)", text):
        kand = kd_map.get(tok)
        if not kand:
            continue
        for k in range(1, min(4, len(kand)) + 1):
            for combo in itertools.combinations(kand, k):
                if abs(sum(abs(b) for _, b in combo) - gesamt) <= 0.02:
                    return [(nr, abs(b)) for nr, b in combo]
    return []


def _eingang_fallback(name, betrag, eing, eing_lief, aliase=None, eing_sk=None):
    """Lieferantenzahlung ohne Rechnungsnummer im Text: Lieferantenname im Bank-Namen + Betrag passt (ggf. mit
    Skonto bis 3,5 %) zu genau einer Rechnung. Bei mehreren Treffern wird nicht geraten."""
    gesamt, nn = abs(betrag), _norm(name)
    kand = []
    for nr, br in eing.items():
        if (br > 0) != (betrag < 0):
            continue
        namen = (aliase or {}).get(eing_lief.get(nr, ""), [eing_lief.get(nr, "")])
        lief_ok = any(len(_norm(x)) >= 3 and _norm(x) in nn for x in namen)
        soll = abs(br)
        if lief_ok and soll > 0 and (abs(soll - gesamt) <= 0.011
                                     or soll * _sk_faktor((eing_sk or {}).get(nr, 0)) - 0.01 <= gesamt <= soll):
            kand.append((nr, soll))
    return kand if len(kand) == 1 else []


def kartenabrechnungen():
    """Ordnet Karten-Sammelgutschriften der Bank ('INIT:CC:ABR:DAT..:BRUTTO..') den Karten-Tagessummen der
    Kassenbuecher zu. Rueckgabe: {bank_id: {betrag, dat, kasse}}; kasse = Text der Kassenbuch-Tage oder None."""
    tage = kartentage()
    out = {}
    for b in db().execute("SELECT id, zweck, name, datum, betrag FROM bank "
                          "WHERE COALESCE(vorgemerkt,0)=0 AND (zweck LIKE '%INIT:CC:ABR%' OR UPPER(name) LIKE '%NEXI%')"):
        if b["betrag"] < 0:  # Lastschrift von Nexi = Entgelte (Rechnung), keine Kartenabrechnung
            continue
        m = re.search(r"DAT(\d{2})\.(\d{2})\.(\d{2}).*?BRUTTO(\d+),(\d{2})", b["zweck"])
        if m:
            brutto = float(f"{m.group(4)}.{m.group(5)}")
            dat = date(2000 + int(m.group(3)), int(m.group(2)), int(m.group(1)))
        elif b["betrag"] > 0:  # NEXI-Gutschrift ohne Detailangaben: Bankdatum und Betrag
            brutto, dat = b["betrag"], date.fromisoformat(b["datum"])
        else:
            continue
        kasse, gedeckt = None, []
        for versatz in range(0, 6):          # Abrechnung kommt meist 1-4 Tage nach dem Kassentag
            for laenge in range(1, 6):       # ... und kann mehrere Tage (Wochenende) zusammenfassen
                tage_liste = [(dat - timedelta(days=versatz + j)).isoformat() for j in range(laenge)]
                # erster/letzter Tag brauchen Kartenumsatz; Tage ohne Kassenbuch (Wochenende) zaehlen 0
                if tage_liste[0] in tage and tage_liste[-1] in tage \
                        and abs(sum(tage.get(t, 0) for t in tage_liste) - brutto) <= 0.01:
                    a, e = tage_liste[-1], tage_liste[0]
                    kasse = _dm(a) if a == e else f"{_dm(a)}\u2013{_dm(e)}"
                    gedeckt = [t for t in tage_liste if t in tage]
                    break
            if kasse:
                break
        out[b["id"]] = dict(betrag=brutto, dat=dat.isoformat(), kasse=kasse, tage=gedeckt,
                            kasse_summe=tage.get(dat.isoformat()))  # Kassenbuch-Credit des NEXI-Tages (zur Fehlersuche)
    return out


def kartentage():
    """{Kassentag: Credit-Summe} = Karten-Zahlungen auf Rechnungen (Kassenbuch) + Credit-Verkaeufe (Kassenjournal)."""
    tage = {r["datum"]: r["s"] for r in db().execute(
        "SELECT datum, ROUND(SUM(betrag),2) s FROM kassenzeilen WHERE zahlart='Karte' GROUP BY datum")}
    for r in db().execute("SELECT datum, ROUND(SUM(credit),2) s FROM kassentage GROUP BY datum"):
        tage[r["datum"]] = round(tage.get(r["datum"], 0) + r["s"], 2)
    return {d: v for d, v in tage.items() if v}


def wg_avis():
    """WERTGARANTIE-Schadenabrechnungen (Info-Schreiben): [{summe, positionen=[(Rechnungsnr, Betrag)]}] aus den abgelegten PDFs."""
    out = []
    for r in db().execute("SELECT datei FROM rechnungen WHERE belegart=? AND datei IS NOT NULL", (WG_AVIS,)).fetchall():
        pfad = BELEGE / r["datei"]
        if not pfad.exists():
            continue
        t = pdf_text(pfad, max_seiten=None)
        m = re.search(r"Summe\s+(\d[\d.]*,\d{2})\s*Euro", t)
        pos = [(nr, abs(_betrag_de(b) or 0)) for nr, b in re.findall(r"(?<!\d)(26[13]\d{4})\s+(\d[\d.]*,\d{2})\s*Euro", t)]
        if m and pos:
            out.append(dict(summe=_betrag_de(m.group(1)) or 0, positionen=pos))
    return out


def lastschrift_avise():
    """JURA-Lastschriftavis: [(Einzugssumme, [(Rechnungsnr, Rechnungsbetrag), ...])]. Die PDF-Schrift ist nicht lesbar,
    deshalb per OCR (einmal je Datei, gespeichert in data/ocr)."""
    out = []
    for r in db().execute("SELECT datei FROM rechnungen WHERE belegart=? AND datei IS NOT NULL", (LAVIS,)).fetchall():
        pfad = BELEGE / r["datei"]
        if not pfad.exists():
            continue
        cache = DATA / "ocr" / (pfad.stem + "_avis.txt")
        if cache.exists():
            text = cache.read_text(encoding="utf-8")
        else:
            eng = _ocr_engine()
            if eng is None:
                continue
            import pymupdf
            teile = []
            for seite in pymupdf.open(pfad):
                res = eng(seite.get_pixmap(dpi=200).tobytes("png"))
                teile += list(res.txts) if res is not None and res.txts else []
            text = "\n".join(teile)
            cache.parent.mkdir(exist_ok=True)
            cache.write_text(text, encoding="utf-8")
        positionen, summe, nr, werte = [], 0.0, None, []
        for z in (x.strip() for x in text.splitlines()):
            if re.fullmatch(r"[A-Z0-9]*(?:RE|GS|G)\d{5,}", z):
                nr, werte = z, []
            elif nr and re.fullmatch(r"-?\d[\d.]*,\d{2}-?", z):
                werte.append(_betrag_de(z))
                if len(werte) == 3:  # Betrag, Skonto, Zahlbetrag
                    positionen.append((nr, abs(werte[0])))
                    summe += werte[2]
                    nr = None
        if positionen:
            out.append((round(summe, 2), positionen))
    return out


def bank_zahlungen():
    """Ordnet Bankbuchungen ueber die Rechnungsnummer im Verwendungszweck Rechnungen zu."""
    ausg = {r["rechnungsnr"]: r["brutto"] for r in db().execute(
        "SELECT rechnungsnr, brutto FROM rechnungen WHERE rechnungsnr<>'' AND belegart IN (?,?,?,?)",
        AUSGANG_RECHNUNGEN + EINNAHME_GUTSCHRIFT)}
    kd_map = {}
    avis = wg_avis()
    lavise = lastschrift_avise()
    liste_eintraege, _ = liste_waehlen(listen_laden(), "alle")  # auch Rechnungen, deren PDF noch fehlt
    for nr, e in liste_eintraege.items():
        if nr.startswith(NUMMERNKREISE):
            ausg.setdefault(nr, e["betrag"])
            kd_map.setdefault(e["kd"], []).append((nr, e["betrag"]))
    eing = {r["rechnungsnr"]: r["brutto"] for r in db().execute(
        "SELECT rechnungsnr, brutto FROM rechnungen WHERE rechnungsnr<>'' AND belegart=?", (EINGANG,))}
    aliase = lieferant_aliase(settings())
    eing_sk = {r["rechnungsnr"]: r["skonto"] or 0 for r in db().execute(
        "SELECT rechnungsnr, skonto FROM rechnungen WHERE rechnungsnr<>'' AND belegart=?", (EINGANG,))}
    eing_lief = {r["rechnungsnr"]: r["lieferant"] or "" for r in db().execute(
        "SELECT rechnungsnr, lieferant FROM rechnungen WHERE rechnungsnr<>'' AND belegart=?", (EINGANG,))}
    out = []
    zahlen_gesamt = set()
    manuell = {r[0]: r[1] for r in db().execute("SELECT bank_id, rechnungsnr FROM bank_zuordnung")}
    # Rechnungen, die schon aus der Kasse oder (chronologisch frueher) per Bank bezahlt sind, kommen fuer Sammelzahlungen nicht mehr in Frage
    bereits_bezahlt = {r[0] for r in db().execute("SELECT DISTINCT rechnungsnr FROM kassenzeilen WHERE rechnungsnr<>''")} | set(manuell.values())
    for b in db().execute("SELECT * FROM bank WHERE COALESCE(vorgemerkt,0)=0 ORDER BY datum, id"):  # vorgemerkt = noch nicht gebucht
        if b["id"] in manuell:  # per Klick einer Rechnung zugeordnet
            out.append(("Kontoauszug", b["datum"], abs(b["betrag"]), manuell[b["id"]],
                        f"{b['name']}: {b['zweck'][:60]} (manuell zugeordnet)", b["id"]))
            continue
        text = f"{b['zweck']} {b['name']}"
        nt = _norm(text)
        treffer = []
        if b["betrag"] > 0:  # Zahlungseingang: Kundenzahlung oder Gutschrift eines Lieferanten
            zahlen = set(re.findall(r"(?<!\d)\d{7}(?!\d)", text))
            treffer += [(nr, abs(ausg[nr])) for nr in ausg if nr in zahlen]
            if not treffer:
                treffer += _ausgang_fallback(text, b["betrag"], ausg, kd_map)
            treffer += [(nr, abs(br)) for nr, br in eing.items() if br < 0 and _nr_im_text(nr, nt)]
        else:  # Zahlungsausgang an Lieferanten
            if "jura" in nt:  # Sammeleinzug laut Lastschriftavis ('sh. Avis vom ...'): Summe = Buchung -> alle Rechnungen daraus
                treffer += next((list(pos) for summe, pos in lavise if abs(summe + b["betrag"]) <= 0.011), [])
            if not treffer:
                treffer += [(nr, abs(br)) for nr, br in eing.items() if br > 0 and _nr_im_text(nr, nt)]
        if not treffer and b["betrag"] > 0 and "wertgarantie" in _norm(text):
            # Schadenabrechnung (Info-Schreiben): Summe = Bankeingang -> die dort genannten Kundenrechnungen sind bezahlt
            for a in avis:
                if abs(a["summe"] - b["betrag"]) <= 0.011 and a["positionen"]:
                    treffer = list(a["positionen"])
                    break
        if not treffer and b["betrag"] > 0 and "ebay" in nt:  # eBay-Auszahlung = Schlussbetrag eines Abrechnungsberichts
            treffer += [(nr, abs(br)) for nr, br in ausg.items() if nr.startswith("eBay-") and abs(abs(br) - b["betrag"]) <= 0.011
                        and nr not in zahlen_gesamt][:1]
        if not treffer and b["betrag"] > 0 and "wertgarantie" in _norm(text) and "provision" not in text.lower():
            # Sammelzahlung ohne Rechnungsnummer ('RENR -') und ohne Schadenabrechnung: noch nicht bezahlte Kundenrechnungen suchen,
            # deren Summe genau dem Betrag entspricht (1-3 Rechnungen, nur wenn die Kombination eindeutig ist)
            grenze = (date.fromisoformat(b["datum"]) - timedelta(days=75)).isoformat()
            frei = [(r["rechnungsnr"], abs(r["brutto"])) for r in db().execute(
                "SELECT rechnungsnr, brutto FROM rechnungen WHERE belegart IN (?,?) AND rechnungsnr<>'' AND brutto>0 AND datum<=? AND datum>=?",
                AUSGANG_RECHNUNGEN[:2] + (b["datum"], grenze)) if r["rechnungsnr"] not in bereits_bezahlt]
            kombis = []
            for n in (1, 2, 3):
                kombis = [cb for cb in itertools.combinations(frei, n) if abs(sum(x[1] for x in cb) - b["betrag"]) <= 0.011]
                if kombis:
                    break
            if len(kombis) == 1:
                treffer = list(kombis[0])
        if not treffer and b["betrag"] > 0 and "wertgarantie" in _norm(text) and "provision" in text.lower():
            offene = [(nr, abs(br)) for nr, br in ausg.items() if abs(abs(br) - b["betrag"]) <= 0.011 and nr not in zahlen_gesamt]
            gut = {r[0] for r in db().execute("SELECT rechnungsnr FROM rechnungen WHERE belegart=?", (WG_GUTSCHRIFT,))}
            offene = [t for t in offene if t[0] in gut]
            if len(offene) == 1:  # monatliche Gutschrift (Beratungshonorar): Betrag passt zu genau einer Gutschrift
                treffer = offene
        if not treffer:  # ohne Rechnungsnummer: Lieferant im Namen + passender Betrag
            treffer += _eingang_fallback(f"{b['name']} {b['zweck']}", b["betrag"], eing, eing_lief, aliase, eing_sk)  # PayPal: Lieferant steht im Zweck
        if not treffer:
            continue
        gesamt = abs(b["betrag"])
        summe = sum(t[1] for t in treffer)
        faktor_min = min(_sk_faktor(eing_sk.get(t[0], 0)) for t in treffer)
        if len(treffer) > 1 and not (abs(summe - gesamt) <= 0.02 or summe * faktor_min <= gesamt <= summe + 0.02):
            continue  # mehrere Rechnungen, Betrag passt nicht -> nicht raten
        faktor = gesamt / summe if len(treffer) > 1 and summe else 1
        for nr, br in treffer:
            bereits_bezahlt.add(nr)
            out.append(("Kontoauszug", b["datum"], gesamt if len(treffer) == 1 else round(br * faktor, 2), nr,
                        f"{b['name']}: {b['zweck'][:70]}", b["id"]))
    return out


def _bezahlt(p, betrag):
    return bool(p) and p["summe"] >= abs(betrag) - 0.01


def zahlungsstand():
    """{Rechnungsnummer: {summe, quellen, am}} aus der Tabelle zahlungen."""
    out = {}
    for r in db().execute("SELECT rechnungsnr, SUM(betrag) s, GROUP_CONCAT(DISTINCT quelle) q, MAX(datum) am, "
                          "GROUP_CONCAT(DISTINCT zahlart) a FROM zahlungen GROUP BY rechnungsnr"):
        out[r["rechnungsnr"]] = dict(summe=r["s"], quellen=r["q"].replace(",", "/"), am=r["am"],
                                     arten=(r["a"] or "").replace(",", "/"))
    return out


def primanota_erkennen():
    """Primanota-PDFs (Buchungsliste der Kasse), die frueher als Ausgangsrechnung/unklar abgelegt wurden, gehoeren zu den
    Kassenbuch-Unterlagen: Belegart 'Primanota' (ohne Nummer/Betrag, nicht in Abgleich, Liste oder 'Zu pruefen')."""
    for r in db().execute("SELECT id, datei FROM rechnungen WHERE datei IS NOT NULL AND (rechnungsnr IS NULL OR rechnungsnr='') "
                          "AND COALESCE(brutto,0)=0 AND pn_geprueft IS NULL AND belegart IN ('Rechnungsausgang Service','Rechnungsausgang Verkauf',?)",
                          (UNKLAR,)).fetchall():
        db().execute("UPDATE rechnungen SET pn_geprueft=1 WHERE id=?", (r["id"],))  # jedes Dokument nur einmal lesen
        pfad = BELEGE / r["datei"]
        if pfad.exists() and pfad.suffix.lower() == ".pdf" and pdf_text(pfad, max_seiten=1).lstrip().upper().startswith("PRIMANOTA"):
            db().execute("UPDATE rechnungen SET belegart='Primanota', lieferant='Primanota', rechnungsnr='', brutto=0 WHERE id=?",
                         (r["id"],))
    db().commit()


def kassenbuch_benennen():
    """Einheitliche Dateinamen 'Kassenbuch_JJJJ-MM-TT_Seite1.pdf' (ebenso 'Primanota_...'). Schon benannte Seiten behalten ihre Reihenfolge,
    neue folgen nach ihrem Originalnamen (1.pdf, 2.pdf, ...)."""
    tage = {}
    for r in db().execute("SELECT id, belegart, datum, notiz, datei FROM rechnungen "
                          "WHERE belegart IN ('Kassenbuch','Primanota') AND datei IS NOT NULL"):
        tage.setdefault((r["belegart"], r["datum"]), []).append(r)

    def reihe(r):
        name = (r["notiz"] or "").split(" | ")[0]
        m = re.match(r"(?:Kassenbuch|Primanota)_\d{4}-\d{2}-\d{2}_Seite(\d+)", name)
        if m:
            return (0, [int(m.group(1))], r["id"])
        return (1, [int(x) for x in re.findall(r"\d+", Path(name).stem)], r["id"])

    for (art, datum), docs in tage.items():
        if not datum:
            continue
        for n, r in enumerate(sorted(docs, key=reihe), 1):
            _, trenner, rest = (r["notiz"] or "").partition(" | ")
            neu = f"{art}_{datum}_Seite{n}{Path(r['datei']).suffix.lower()}" + trenner + rest
            if neu != r["notiz"]:
                db().execute("UPDATE rechnungen SET notiz=? WHERE id=?", (neu, r["id"]))
    db().commit()


def zahlungen_synchronisieren():
    """Liest neue Kassenbuecher, ordnet Bankbuchungen zu und setzt daraus den Zahlstatus der Rechnungen.
    'bezahlt' entsteht ausschliesslich aus Kassenbuch und Kontoauszug."""
    primanota_erkennen()
    bestelluebersicht_erkennen()
    bestellung_zuordnen()
    kassenbuch_benennen()
    geprueft = {r[0] for r in db().execute("SELECT dokument_id FROM kasse_geprueft")}
    mit_tag = {r[0] for r in db().execute("SELECT dokument_id FROM kassentage")}
    for r in db().execute("SELECT id, datei FROM rechnungen WHERE belegart='Kassenbuch' AND datei IS NOT NULL").fetchall():
        if r["id"] in geprueft and r["id"] in mit_tag:
            continue
        pfad = BELEGE / r["datei"]
        if pfad.exists() and pfad.suffix.lower() == ".pdf":
            arten = kassenbuch_zahlarten(pfad)
            for datum, teil in kassen_abschnitte(pdf_text(pfad, max_seiten=None)):
                tag = kassenjournal_summen(teil)
                m = re.search(r"Kassenbestand:\s*(-?[\d.]+) ?(?:€|)", teil)
                db().execute("INSERT OR REPLACE INTO kassentage(dokument_id,datum,credit,bar,scheck,bestand) VALUES(?,?,?,?,?,?)",
                             (r["id"], datum, tag["credit"], tag["bar"], tag["scheck"], kasse_zahl(m.group(1)) if m else None))
                for z in kassenbuch_zeilen(teil):
                    db().execute("INSERT OR IGNORE INTO kassenzeilen(dokument_id,datum,beleg,name,betrag,zeit,rechnungsnr,zahlart) "
                                 "VALUES(?,?,?,?,?,?,?,?)", (r["id"], z["datum"], z["beleg"], z["name"], z["betrag"],
                                                             z["zeit"], z["rechnungsnr"], arten.get(z["beleg"], "Kasse")))
            db().execute("INSERT OR IGNORE INTO kasse_geprueft(dokument_id) VALUES(?)", (r["id"],))
    for r in db().execute("SELECT id, datei, datum FROM rechnungen WHERE belegart=? AND (skonto_v2 IS NULL OR lastschrift IS NULL)", (EINGANG,)).fetchall():
        pfad = BELEGE / r["datei"] if r["datei"] else None  # Skonto-Prozent, Frist und Zahlbetrag aus der Rechnung
        gross = bool(pfad and pfad.exists() and pfad.stat().st_size > 15_000_000)  # riesige Scans: nur die ersten Seiten (sonst OCR minutenlang)
        txt = pdf_text(pfad, max_seiten=3 if gross else None) if pfad and pfad.exists() else ""
        pct, bis, zahl = skonto_info(txt, r["datum"])
        db().execute("UPDATE rechnungen SET skonto=?, skonto_bis=?, skonto_zahl=?, skonto_v2=1, lastschrift=? WHERE id=?",
                     (pct, bis, zahl, 1 if ist_lastschrift_text(txt) else 0, r["id"]))
    ids = "(SELECT id FROM rechnungen)"
    db().execute(f"DELETE FROM kassenzeilen WHERE dokument_id NOT IN {ids}")
    db().execute(f"DELETE FROM kasse_geprueft WHERE dokument_id NOT IN {ids}")
    db().execute(f"DELETE FROM kassentage WHERE dokument_id NOT IN {ids}")
    db().execute("DELETE FROM zahlungen")
    db().execute("INSERT INTO zahlungen(quelle,datum,betrag,rechnungsnr,info,zahlart) "
                 "SELECT 'Kassenbuch', datum, betrag, rechnungsnr, 'Beleg '||beleg||' '||name, COALESCE(zahlart,'Kasse') "
                 "FROM kassenzeilen")
    for q, datum, betrag, nr, info, bank_id in bank_zahlungen():
        db().execute("INSERT INTO zahlungen(quelle,datum,betrag,rechnungsnr,info,bank_id,zahlart) VALUES(?,?,?,?,?,?,?)",
                     (q, datum, betrag, nr, info, bank_id, "Bank"))
    pay = zahlungsstand()
    quitt = {r[0]: r[1] for r in db().execute("SELECT rechnungsnr, am FROM quittiert")}
    quitt_bezahlt = {r[0] for r in db().execute("SELECT rechnungsnr FROM quittiert WHERE bemerkung LIKE 'bezahlt%'")}  # von Hand als bezahlt bestaetigt
    abzug_set = lieferanten_abzug(settings())
    storniert = {r[0]: r[1] for r in db().execute(
        "SELECT rechnungsnr, MAX(datum) FROM rechnungen WHERE rechnungsnr<>'' AND belegart IN (?,?,?) AND brutto<0 "
        "AND lower(COALESCE(notiz,'')) LIKE '%storno%' GROUP BY rechnungsnr", AUSGANG_RECHNUNGEN)}
    for r in db().execute("SELECT id, rechnungsnr, brutto, belegart, lieferant, zahlung, zahl_am, zahl_quelle, zahl_art, skonto FROM rechnungen "
                          "WHERE rechnungsnr<>'' AND belegart IN (?,?,?,?,?)", AUSGANG_RECHNUNGEN + (EINGANG,) + EINNAHME_GUTSCHRIFT).fetchall():
        p, soll = pay.get(r["rechnungsnr"]), abs(r["brutto"] or 0)
        abzug_ok = r["belegart"] == EINGANG and r["lieferant"] in abzug_set  # z. B. GLS: Gutschriften werden abgezogen
        if p and (p["summe"] >= soll - 0.01 or (r["belegart"] == EINGANG and p["summe"] >= soll * _sk_faktor(r["skonto"] or 0))
                  or (abzug_ok and p["summe"] > 0)):
            z = "bezahlt"
        elif p and p["summe"] > 0:
            z = "teilweise"
        else:
            z = "offen"
        am, quelle, art = (p["am"], p["quellen"], p["arten"]) if p else (None, None, None)
        if not p and (soll < 0.005 or r["rechnungsnr"] in quitt_bezahlt) and r["rechnungsnr"] in quitt:  # 0,00-Rechnung ohne Zahlung bzw. von Hand als bezahlt bestaetigt
            z, am, quelle, art = "bezahlt", quitt[r["rechnungsnr"]], "Bestätigt", ""
        elif p and z == "teilweise" and r["rechnungsnr"] in quitt_bezahlt and r["rechnungsnr"] in quitt:  # Restbetrag von Hand als erledigt bestaetigt (z. B. Stripe-Gebuehr)
            z, am, quelle, art = "bezahlt", p["am"], p["quellen"] + ", Bestätigt", p["arten"]
        if r["rechnungsnr"] in storniert and r["belegart"] in AUSGANG_RECHNUNGEN and not p:  # Original und Storno: nichts mehr offen
            z, am, quelle, art = "bezahlt", storniert[r["rechnungsnr"]], "Storniert", ""
        if (z, r["zahl_am"], r["zahl_quelle"], r["zahl_art"]) != (r["zahlung"], am, quelle, art) and not (
                z == r["zahlung"] == "offen" and not r["zahl_am"] and not r["zahl_art"]):
            db().execute("UPDATE rechnungen SET zahlung=?, zahl_am=?, zahl_quelle=?, zahl_art=? WHERE id=?",
                         (z, am, quelle, art, r["id"]))
    db().commit()


ZAHLUNGEN = """
<div class=card><h2>Stand</h2>
<table><tr><th>Quelle</th><th class=r>Buchungen / Zeilen</th><th class=r>davon Rechnungen zugeordnet</th></tr>
<tr><td>Kassenbuch ({{kassen_docs}} Dokumente)</td><td class=r>{{kassen_n}}</td><td class=r>{{kassen_n}}</td></tr>
<tr><td>Kontoauszug</td><td class=r>{{bank_n}}</td><td class=r>{{bank_zugeordnet}}</td></tr>
{% if karten_zeilen %}<tr><td>&nbsp;&nbsp;davon EC-Karteneingänge (NEXI Germany &harr; Kassenbuch)</td><td class=r>{{karten_zeilen|length}}</td><td class=r>{{karten_gefunden}}</td></tr>{% endif %}</table>
<small>Kontoauszüge (CSV/CAMT) legst du in den Eingangsordner, die App liest sie automatisch ein.<br>
Rechnungen gelten nur als &bdquo;bezahlt&ldquo;, wenn hier eine Zahlung zugeordnet ist (Skonto bis 3,5 % bei Eingangsrechnungen).
Offene Rechnungen: <a href="{{url_for('index',zahlung='unbezahlt')}}">anzeigen</a></small></div>
<div class=card><h2>Zugeordnete Zahlungen ({{zahlungen|length}})</h2>
<table><tr><th>Datum</th><th>Quelle</th><th>Zahlart</th><th>Rg.-Nr.</th><th class=r>Betrag</th><th>Info</th></tr>
{% for z in zahlungen %}<tr><td>{{z.datum}}</td><td>{{z.quelle}}</td><td>{{z.zahlart}}</td><td>{{z.rechnungsnr}}</td>
<td class=r>{{'%.2f'|format(z.betrag)|replace('.',',')}}</td><td><small>{{z.info}}</small></td></tr>
{% else %}<tr><td colspan=6>Noch keine Zahlungen. Lade ein Kassenbuch (Monatsunterlagen) oder einen Kontoauszug hoch.</td></tr>{% endfor %}</table></div>
{% if karten_zeilen %}<div class=card><h2>EC-Karteneingänge (NEXI Germany): Bank &harr; Kassenbuch ({{karten_zeilen|length}})</h2>
<table><tr><th>Bank-Datum</th><th>Kassentag laut NEXI</th><th class=r>Betrag</th><th>Kartenumsätze laut Kassenbuch vom</th></tr>
{% for k in karten_zeilen %}<tr><td>{{k.datum}}</td><td>{{k.tag[8:]}}.{{k.tag[5:7]}}.{{k.tag[:4]}}</td><td class=r>{{'%.2f'|format(k.betrag)|replace('.',',')}}</td>
<td>{% if k.kasse %}<b style="color:#047857">&#10003; {{k.kasse}}</b>{% elif k.summe is not none %}<span style="color:#b45309">Kassenbuch {{k.tag[8:]}}.{{k.tag[5:7]}}.: {{'%.2f'|format(k.summe)|replace('.',',')}} &euro; &ndash; Differenz {{'%.2f'|format(k.betrag - k.summe)|replace('.',',')}} &euro;</span>{% else %}<span style="color:#b45309">kein Kassenbuch für diesen Tag vorhanden</span>{% endif %}</td></tr>{% endfor %}</table></div>{% endif %}
{% if offen_bank %}<div class=card><h2>Nicht zugeordnete Bankbuchungen ({{offen_bank|length}})</h2>
<table><tr><th>Datum</th><th class=r>Betrag</th><th>Name</th><th>Verwendungszweck</th></tr>
{% for b in offen_bank %}<tr><td>{{b.datum}}</td><td class=r>{{'%.2f'|format(b.betrag)|replace('.',',')}}</td><td>{{b.name}}</td><td><small>{{b.zweck}}</small></td></tr>{% endfor %}
</table></div>{% endif %}"""


@app.route("/zahlungen", methods=["GET", "POST"])
def zahlungen_seite():
    if request.method == "POST":
        neu = doppelt = 0
        for up in request.files.getlist("auszug"):
            if not up.filename:
                continue
            daten = up.read()
            try:
                buchungen = parse_kontoauszug(daten, up.filename)
            except Exception as e:  # noqa: BLE001
                flash(f"{up.filename}: nicht lesbar ({e}).")
                continue
            if not buchungen:
                flash(f"{up.filename}: keine Buchungen erkannt. Bitte CSV oder CAMT.053 aus dem Online-Banking verwenden.")
                continue
            for b in buchungen:
                if bank_buchung_aufnehmen(db(), b, up.filename):
                    neu += 1
                else:
                    doppelt += 1
            (DATA / "kontoauszuege").mkdir(exist_ok=True)
            (DATA / "kontoauszuege" / f"{datetime.now():%Y%m%d-%H%M%S}_{secure_filename(up.filename)}").write_bytes(daten)
        db().commit()
        zahlungen_synchronisieren()
        if neu or doppelt:
            flash(f"{neu} neue Buchungen eingelesen" + (f", {doppelt} bereits vorhanden (übersprungen)." if doppelt else "."))
        return redirect(url_for("zahlungen_seite"))
    zahlungen_synchronisieren()
    zahlungen = db().execute("SELECT * FROM zahlungen ORDER BY datum DESC, id DESC").fetchall()
    zugeordnet = {r[0] for r in db().execute("SELECT DISTINCT bank_id FROM zahlungen WHERE bank_id IS NOT NULL")}
    alle_bank = db().execute("SELECT * FROM bank ORDER BY datum DESC, id DESC").fetchall()
    karten = kartenabrechnungen()
    karte_ok = {i for i, k in karten.items() if k["kasse"]}
    start = settings()["start_datum"]
    offen_bank = [b for b in alle_bank if b["id"] not in zugeordnet and b["id"] not in karten
                  and b["datum"] >= start]  # Karten: eigene Tabelle
    n_zug = len([b for b in alle_bank if b["id"] in zugeordnet or b["id"] in karte_ok])
    karten_zeilen = [dict(datum=b["datum"], betrag=karten[b["id"]]["betrag"], kasse=karten[b["id"]]["kasse"],
                          tag=karten[b["id"]]["dat"], summe=karten[b["id"]]["kasse_summe"])
                     for b in alle_bank if b["id"] in karten and b["datum"] >= start]
    return page(ZAHLUNGEN, zahlungen=zahlungen, offen_bank=offen_bank, karten_zeilen=karten_zeilen,
                karten_gefunden=len(karte_ok), bank_n=db().execute("SELECT COUNT(*) FROM bank").fetchone()[0],
                bank_zugeordnet=n_zug, kassen_n=db().execute("SELECT COUNT(*) FROM kassenzeilen").fetchone()[0],
                kassen_docs=db().execute("SELECT COUNT(*) FROM kasse_geprueft").fetchone()[0])


# ---------------------------------------------------------------- Bank: Eingangsrechnungen gegen Kontoauszug
BANK = """
<style>details.bank{background:#fff;border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:6px;margin-bottom:10px;padding:0 18px}details.bank>summary{cursor:pointer;font:600 14px Tahoma,Arial,sans-serif;color:var(--head);padding:9px 0}details.bank[open]{padding-bottom:14px}details.bank[open]>summary{border-bottom:1px solid var(--line);margin-bottom:10px}</style>
<form method=get class=card style="display:flex;gap:12px;align-items:end;flex-wrap:wrap">
 <div><label>Monat</label><input type=month name=monat value="{{monat}}"></div>
 <button>Filtern</button> <a class="btn sek" href="{{url_for('bank_seite')}}">Zurücksetzen</a>
 <button type=submit formmethod=post formaction="{{url_for('bank_aktualisieren')}}" class=sek>&#8635; Aktualisieren</button></form>
<form method=post action="{{url_for('bank_kontrolliert_speichern')}}" class=card style="display:flex;gap:12px;align-items:end;flex-wrap:wrap">
 <input type=hidden name=zurueck value="{{zurueck}}">
 <div><label>Letzte Buchung kontrolliert am</label><input type=date name=datum value="{{kontrolliert}}" style="width:auto"></div>
 <div style="flex:1;min-width:260px"><label>Letzte Buchung war (Text)</label><input type=text name=buchung_text value="{{kontrolliert_text}}" placeholder="z. B. Überweisung JURA 12.11., 1.234,56 €" style="width:100%"></div>
 <button class=sek>Speichern</button>
 <button class=sek name=heute value=1 title="Setzt das Datum der neuesten Buchung im Kontoauszug">Alles bis zur neuesten Buchung kontrolliert</button>
 <small>{% if kontrolliert %}Seit diesem Datum: <b>{{neu_seit_kontrolle}}</b> neue Buchung{{'en' if neu_seit_kontrolle != 1}} im Kontoauszug (neueste vom {{neueste_buchung}}).{% else %}Noch nichts eingetragen. Neueste Buchung im Kontoauszug: {{neueste_buchung}}.{% endif %}</small></form>
<details class=bank><summary>Offene Rechnungen &ndash; Stand laut Kontoauszug</summary>
{% if bank_n == 0 %}<p style="color:#b45309"><b>Noch kein Kontoauszug vorhanden.</b> Lege eine CSV/CAMT-Datei in den Eingangsordner, die App liest sie automatisch ein.</p>{% endif %}
<table style="max-width:640px"><tr><th>Eingangsrechnungen</th><th class=r>Anzahl</th><th class=r>Summe brutto</th></tr>
{% for z in summen %}<tr><td class="z-{{z.klasse}}">{{z.name}}</td><td class=r>{{z.n}}</td><td class=r>{{'%.2f'|format(z.summe)|replace('.',',')}}</td></tr>{% endfor %}
<tr><td class="z-offen">Zahlungen ohne Rechnung (Bankausgänge)</td><td class=r>{{ohne|length}}</td><td class=r>{{'%.2f'|format(ohne_summe)|replace('.',',')}}</td></tr></table>
<small>&bdquo;Bezahlt&ldquo; heißt: Die Zahlung wurde im Kontoauszug über Rechnungsnummer oder Lieferant + Betrag gefunden (Skonto bis 3,5 % ist erlaubt).</small></details>
{% macro credit_tabelle(titel, liste, summe, hinweis, offen) %}<details class=bank><summary>{{titel}} ({{liste|length}}) &ndash; {{'%.2f'|format(summe)|replace('.',',')}} &euro;</summary>{{hinweis|safe}}
<table style="max-width:640px"><tr><th>Kassentag(e)</th><th class=r>Betrag Credit</th><th>Bank</th></tr>
{% for c in liste %}<tr><td>{{c.kasse}}</td><td class=r>{{'%.2f'|format(c.betrag)|replace('.',',')}}</td><td>{{c.bank}}</td></tr>
{% else %}<tr><td colspan=3>Keine Einträge{{' in diesem Monat' if monat}}.</td></tr>{% endfor %}
<tr style="font-weight:bold;border-top:2px solid #333"><td>Endsumme</td><td class=r>{{'%.2f'|format(summe)|replace('.',',')}}</td><td></td></tr></table></details>{% endmacro %}
{% macro rg_tabelle(titel, liste, summe, offen) %}<details class=bank><summary>{{titel}} ({{liste|length}}) &ndash; {{'%.2f'|format(summe)|replace('.',',')}} &euro;</summary>
<table><tr><th>Datum</th><th>Lieferant</th><th>Rg.-Nr.</th><th class=r>Brutto</th><th>Zahlung</th><th>Bezahlt am</th><th>Bankbuchung</th><th></th></tr>
{% for r in liste %}<tr><td>{{r.datum}}</td><td>{{r.lieferant}}</td><td>{{r.rechnungsnr}}</td>
<td class=r>{% if r.brutto %}{{'%.2f'|format(r.brutto)|replace('.',',')}}{% else %}<span style="color:#b45309">Betrag fehlt</span>{% endif %}</td>
<td class="z-{{r.zahlung or 'offen'}}">{{r.zahlung or 'offen'}}{% if r.rechnungsnr in vorgemerkt %}<br><small style="color:#6b7280;font-weight:400">&#9719; vorgemerkt {{vorgemerkt[r.rechnungsnr]}}</small>{% endif %}</td>
<td>{% if r.zahl_am %}{{r.zahl_am[8:]}}.{{r.zahl_am[5:7]}}.{{r.zahl_am[:4]}}{% endif %}</td>
<td><small>{{info.get(r.rechnungsnr,'')}}</small>{% if r.abzug %}<br><b style="color:#1d4ed8">Abzug {{'%.2f'|format(r.abzug)|replace('.',',')}} &euro;</b>{% endif %}{% if r.skonto_hinweis %}<br><b style="color:#b45309">{{r.skonto_hinweis}}</b>{% endif %}</td>
<td>{% if r.datei %}<a href="{{url_for('beleg',rid=r.id)}}" target=_blank>PDF</a> &middot; {% endif %}<a href="{{url_for('bearbeiten',rid=r.id)}}">bearbeiten</a></td></tr>
{% else %}<tr><td colspan=8>Keine Rechnungen{{' in diesem Monat' if monat}}.</td></tr>{% endfor %}
<tr style="font-weight:bold;border-top:2px solid #333"><td colspan=3>Endsumme</td><td class=r>{{'%.2f'|format(summe)|replace('.',',')}}</td><td colspan=4></td></tr></table></details>{% endmacro %}
{% if skonto_liste %}<details class=bank id=skonto style="border-left-color:#b45309"><summary style="color:#b45309">Skonto-Fristen ({{skonto_liste|length}}) &ndash; spart {{'%.2f'|format(skonto_liste|sum(attribute='spart'))|replace('.',',')}} &euro;</summary>
<p><small>Offene Rechnungen mit Skonto: bis zur Frist nur den Zahlbetrag überweisen.</small></p>
<table><tr><th>Zahlen bis</th><th>Lieferant</th><th>Rg.-Nr.</th><th class=r>Rechnung</th><th class=r>Zahlbetrag</th><th class=r>Skonto %</th><th class=r>spart</th><th></th></tr>
{% for r in skonto_liste %}<tr><td {{'style="color:#b91c1c;font-weight:700"'|safe if r.rest<=3}}>{{r.bis}}{% if r.rest<=3 %} <small>({{'heute' if r.rest==0 else 'in %d Tg.'|format(r.rest)}})</small>{% endif %}</td>
<td>{{r.lieferant}}</td><td>{{r.rechnungsnr}}{% if r.rechnungsnr in vorgemerkt %}<br><small style="color:#6b7280">&#9719; vorgemerkt {{vorgemerkt[r.rechnungsnr]}}</small>{% endif %}</td><td class=r>{{'%.2f'|format(r.brutto)|replace('.',',')}}</td>
<td class=r><b>{{'%.2f'|format(r.zahl)|replace('.',',')}}</b></td><td class=r>{{'%g'|format(r.skonto)|replace('.',',')}}</td><td class=r>{{'%.2f'|format(r.spart)|replace('.',',')}}</td>
<td><a href="{{url_for('bearbeiten',rid=r.id)}}">prüfen</a></td></tr>{% endfor %}</table></details>{% endif %}
{{ rg_tabelle('Offene Rechnungen', offene_liste, offene_summe, true) }}
{{ rg_tabelle('Bezahlte Rechnungen', bezahlte_liste, bezahlte_summe, false) }}
{% if eingaenge %}<details class=bank id=eingaenge open style="border-left-color:#b45309"><summary style="color:#b45309">Bankeingänge ohne Zuordnung ({{eingaenge|length}}) &ndash; {{'%.2f'|format(eingaenge_summe)|replace('.',',')}} &euro;</summary>
<p><small>Geldeingänge auf dem Konto, die zu keiner Rechnung und keiner Kartenabrechnung gehören (z. B. Stripe/Online-Shop, PayPal, Überweisungen ohne Rechnungsnummer).</small></p>
<table><tr><th>Datum</th><th>Von</th><th>Verwendungszweck</th><th class=r>Betrag</th><th>Ausgangsrechnung zuordnen</th><th></th></tr>
{% for e in eingaenge %}<tr><td>{{e.datum[8:10]}}.{{e.datum[5:7]}}.{{e.datum[:4]}}</td><td>{{e.name}}</td><td><small>{{e.zweck[:90]}}</small></td><td class=r>{{'%.2f'|format(e.betrag)|replace('.',',')}}</td>
<td><form method=post action="{{url_for('bank_zuordnen')}}" style="display:flex;gap:6px"><input type=hidden name=bank_id value="{{e.id}}"><input type=hidden name=zurueck value="{{zurueck}}">
<select name=rechnungsnr required style="max-width:320px;padding:4px"><option value="">&ndash; offene Rechnung wählen &ndash;</option>
{% for k in e.kandidaten %}<option value="{{k.rechnungsnr}}">{{k.rechnungsnr}} &middot; {{k.lieferant}} &middot; {{'%.2f'|format(k.brutto)|replace('.',',')}} &euro;</option>{% endfor %}</select>
<button class=sek>Zuordnen</button></form></td>
<td><form method=post action="{{url_for('bank_ignorieren')}}" style="display:flex;gap:6px"><input type=hidden name=bank_id value="{{e.id}}"><input type=hidden name=zurueck value="{{zurueck}}">
<input name=grund placeholder="Grund (optional)" style="width:130px;padding:4px"><button class=sek>Ausblenden</button></form></td></tr>{% endfor %}</table></details>{% endif %}
{{ credit_tabelle('Credit-Zahlungen: Geldeingang offen', credit_offen, credit_offen_summe, '<p><small>Kartenumsätze aus Kassenbuch und Kassenjournal, zu denen noch keine NEXI-Gutschrift auf dem Konto gefunden wurde &ndash; hier prüfen, ob das Geld ankommt.</small></p>', true) }}
{{ credit_tabelle('Credit-Zahlungen: Geldeingang bestätigt', credit_ok, credit_ok_summe, '', false) }}
<details class=bank><summary>Bankausgänge ohne Rechnung ({{ohne|length}}) &ndash; {{'%.2f'|format(ohne_summe)|replace('.',',')}} &euro;</summary>
<p><small>Zahlungen vom Konto, zu denen keine Eingangsrechnung gefunden wurde &ndash; entweder fehlt die Rechnung in der App oder es braucht keinen Beleg
(z. B. Versicherung, Steuer). Dann auf &bdquo;Kein Beleg nötig&ldquo; klicken. Gehört die Zahlung zu einer vorhandenen Rechnung, wähle sie
aus und klicke &bdquo;Zuordnen&ldquo;.</small></p>
<table><tr><th>Datum</th><th>Empfänger</th><th>Verwendungszweck</th><th class=r>Betrag</th><th>Rechnung zuordnen</th><th></th></tr>
{% for b in ohne %}<tr><td>{{b.datum}}</td><td>{{b.name}}{% if b.vorgemerkt %}<br><small style="color:#b45309">vorgemerkt &ndash; noch nicht gebucht</small>{% endif %}</td><td><small>{{b.zweck[:90]}}</small></td><td class=r>{{'%.2f'|format(b.betrag)|replace('.',',')}}</td>
<td><form method=post action="{{url_for('bank_zuordnen')}}" style="display:flex;gap:6px"><input type=hidden name=bank_id value="{{b.id}}"><input type=hidden name=zurueck value="{{zurueck}}">
<select name=rechnungsnr required style="max-width:300px;padding:4px"><option value="">&ndash; offene Rechnung wählen &ndash;</option>
{% for k in b.kandidaten %}<option value="{{k.rechnungsnr}}">{{k.lieferant}} &middot; {{k.rechnungsnr}} &middot; {{'%.2f'|format(k.brutto)|replace('.',',')}} &euro;</option>{% endfor %}</select>
<button class=sek>Zuordnen</button></form></td>
<td><form method=post action="{{url_for('bank_ignorieren')}}" style="display:flex;gap:6px"><input type=hidden name=bank_id value="{{b.id}}"><input type=hidden name=zurueck value="{{zurueck}}">
<input name=grund placeholder="Grund (optional)" style="width:150px;padding:4px"><button class=sek>Kein Beleg nötig</button></form></td></tr>
{% else %}<tr><td colspan=6 style="color:#047857"><b>&#10003; Alle Bankausgänge sind Rechnungen zugeordnet.</b></td></tr>{% endfor %}</table>
{% if manuell_liste %}<details style="margin-top:12px"><summary>{{manuell_liste|length}} von Hand zugeordnet</summary>
<table>{% for m in manuell_liste %}<tr><td>{{m.datum}}</td><td>{{m.name}}</td><td class=r>{{'%.2f'|format(m.betrag)|replace('.',',')}}</td><td>&rarr; Rechnung {{m.rechnungsnr}}</td>
<td><form method=post action="{{url_for('bank_zuordnung_loesen')}}"><input type=hidden name=bank_id value="{{m.id}}"><input type=hidden name=zurueck value="{{zurueck}}"><button class=sek>Zuordnung lösen</button></form></td></tr>{% endfor %}</table></details>{% endif %}
{% if ignoriert %}<details style="margin-top:12px"><summary>{{ignoriert|length}} als &bdquo;kein Beleg nötig&ldquo; markiert</summary>
<table>{% for b in ignoriert %}<tr><td>{{b.datum}}</td><td>{{b.name}}</td><td class=r>{{'%.2f'|format(b.betrag)|replace('.',',')}}</td><td><small>{{b.grund}}</small></td>
<td>{% if not b.auto %}<form method=post action="{{url_for('bank_ignorieren')}}"><input type=hidden name=bank_id value="{{b.id}}"><input type=hidden name=aufheben value=1><input type=hidden name=zurueck value="{{zurueck}}"><button class=sek>wieder anzeigen</button></form>{% endif %}</td></tr>{% endfor %}</table></details>{% endif %}</details>"""


def vorgemerkte_zahlungen(rechnungen):
    """{Rechnungsnr: Datum} fuer offene Eingangsrechnungen, zu denen eine noch nicht gebuchte (vorgemerkte) Abbuchung passt."""
    offen = {r["rechnungsnr"]: r for r in rechnungen if r["rechnungsnr"] and r["zahlung"] != "bezahlt" and (r["brutto"] or 0) > 0}
    if not offen:
        return {}
    eing = {nr: r["brutto"] for nr, r in offen.items()}
    lief = {nr: r["lieferant"] or "" for nr, r in offen.items()}
    sk = {nr: r["skonto"] or 0 for nr, r in offen.items()}
    aliase, avise, out = lieferant_aliase(settings()), None, {}
    for b in db().execute("SELECT * FROM bank WHERE vorgemerkt=1 AND betrag<0 ORDER BY datum"):
        text = f"{b['name']} {b['zweck']}"
        nt = _norm(text)
        treffer = [nr for nr in eing if _nr_im_text(nr, nt)]
        if not treffer and "jura" in nt:
            avise = lastschrift_avise() if avise is None else avise
            treffer = next(([nr for nr, _ in pos] for summe, pos in avise if abs(summe + b["betrag"]) <= 0.011), [])
        if not treffer:
            treffer = [nr for nr, _ in _eingang_fallback(text, b["betrag"], eing, lief, aliase, sk)]
        for nr in treffer:
            out[nr] = f"{b['datum'][8:]}.{b['datum'][5:7]}."
    return out


@app.route("/bank")
def bank_seite():
    zahlungen_synchronisieren()
    monat = request.args.get("monat", "")
    sql, par = "SELECT * FROM rechnungen WHERE belegart=?", [EINGANG]
    if monat:
        sql += " AND substr(datum,1,7)=?"
        par.append(monat)
    start = settings()["start_datum"]
    # Anzeige ab Startdatum; aeltere Rechnungen nur, wenn noch nicht (ganz) bezahlt oder erst ab Startdatum bezahlt
    alle_rechnungen = [dict(r) for r in db().execute(sql + " ORDER BY datum DESC, id DESC", par)
                       if (r["datum"] or "") >= start or r["zahlung"] != "bezahlt" or (r["zahl_am"] or "") >= start]
    pay, abzug_set = zahlungsstand(), lieferanten_abzug(settings())
    lastschrift_set = lieferanten_lastschrift(settings())
    for r in alle_rechnungen:  # Abzug = Rechnung - tatsaechliche Zahlung (nur bei Lieferanten mit 'abzug')
        p = pay.get(r["rechnungsnr"])
        diff = abs(r["brutto"] or 0) - (p["summe"] if p else 0)
        r["abzug"] = diff if p and (r["lieferant"] in abzug_set or r["skonto"]) and r["zahlung"] == "bezahlt" and diff > 0.01 else 0
        r["skonto_hinweis"] = ""
        zahl_sk = skonto_zahlbetrag(r)
        if r.get("skonto_bis") and zahl_sk and not r.get("lastschrift") and r["lieferant"] not in lastschrift_set:  # Lastschrift: Lieferant zieht selbst ein
            ersparnis = f'{abs(r["brutto"] or 0) - zahl_sk:.2f}'.replace(".", ",")
            zahl = f'{zahl_sk:.2f}'.replace(".", ",")
            bis = f'{r["skonto_bis"][8:]}.{r["skonto_bis"][5:7]}.{r["skonto_bis"][:4]}'
            if r["zahlung"] != "bezahlt" and r["skonto_bis"] >= date.today().isoformat():
                r["skonto_hinweis"] = f"Skonto bis {bis}: nur {zahl} € zahlen (spart {ersparnis} €)"
            elif r["zahlung"] != "bezahlt":
                r["skonto_hinweis"] = f"Skonto-Frist abgelaufen ({bis})"
            elif p and p["summe"] > zahl_sk + 0.01 and p["am"] and p["am"] <= r["skonto_bis"] and not r["abzug"]:
                r["skonto_hinweis"] = f"Skonto nicht genutzt ({ersparnis} € möglich bis {bis})"
    summen = []
    for name, klasse, test in (("offen", "offen", lambda r: (r["zahlung"] or "offen") == "offen"),
                               ("teilweise bezahlt", "teilweise", lambda r: r["zahlung"] == "teilweise"),
                               ("bezahlt", "bezahlt", lambda r: r["zahlung"] == "bezahlt")):
        gruppe = [r for r in alle_rechnungen if test(r)]
        summen.append(dict(name=name, klasse=klasse, n=len(gruppe), summe=sum(abs(r["brutto"] or 0) for r in gruppe)))
    offene_liste = [r for r in alle_rechnungen if r["zahlung"] != "bezahlt"]  # offen + teilweise bezahlt
    bezahlte_liste = [r for r in alle_rechnungen if r["zahlung"] == "bezahlt"]
    info = {r[0]: r[1] for r in db().execute(
        "SELECT rechnungsnr, GROUP_CONCAT(substr(info,1,60), ' | ') FROM zahlungen WHERE quelle='Kontoauszug' GROUP BY rechnungsnr")}
    zug = {r[0] for r in db().execute("SELECT DISTINCT bank_id FROM zahlungen WHERE bank_id IS NOT NULL")}
    ign = {r[0]: r[1] for r in db().execute("SELECT bank_id, grund FROM bank_ignoriert")}
    bsql, bpar = "SELECT * FROM bank WHERE betrag<0 AND datum>=?", [start]
    if monat:
        bsql += " AND substr(datum,1,7)=?"
        bpar.append(monat)
    ohne, ignoriert = [], []
    for b in db().execute(bsql + " ORDER BY datum DESC, id DESC", bpar):
        if b["id"] in zug:
            continue
        text = f"{b['name']} {b['zweck']}".lower()
        if b["id"] in ign:
            ignoriert.append(dict(dict(b), grund=ign[b["id"]] or ""))
        elif any(k in text for k in BANK_OHNE_BELEG):
            ignoriert.append(dict(dict(b), grund="Bankentgelt \u2013 kein Beleg nötig", auto=True))
        else:
            ohne.append(dict(b))
    karten = kartenabrechnungen()
    ab_nr = {r[0]: r[1] for r in db().execute("SELECT substr(rechnungsnr,1,4), MIN(substr(rechnungsnr,1,7)) FROM rechnungen "
                                              "WHERE belegart LIKE 'Rechnungsausgang%' AND rechnungsnr GLOB '26[13][01]*' AND datum>=? GROUP BY 1", (start,))}
    eingaenge = []  # Geldeingaenge ohne Zuordnung (Stripe/Online-Shop, PayPal, Ueberweisungen ohne Rechnungsnummer ...)
    esql, epar = "SELECT * FROM bank WHERE betrag>0 AND COALESCE(vorgemerkt,0)=0 AND datum>=?", [start]
    if monat:
        esql += " AND substr(datum,1,7)=?"
        epar.append(monat)
    for b in db().execute(esql + " ORDER BY datum DESC, id DESC", epar):
        if b["id"] in zug or b["id"] in karten or b["id"] in ign:
            continue
        nrn = re.findall(r"(?<!\d)(26(?:10|30|31)\d{3})(?!\d)", b["zweck"])
        if nrn and all(n < ab_nr[n[:4]] for n in nrn if n[:4] in ab_nr):  # Rechnung stammt aus der Zeit vor dem Start (Altbestand): ausblenden
            continue
        eingaenge.append(dict(b))
    offene_ausgang = db().execute("SELECT rechnungsnr, lieferant, brutto, datum FROM rechnungen WHERE belegart IN (?,?,?) AND rechnungsnr<>'' "
                                  "AND COALESCE(zahlung,'offen')<>'bezahlt' AND brutto IS NOT NULL AND brutto<>0 ORDER BY datum DESC",
                                  AUSGANG_RECHNUNGEN).fetchall()
    for e in eingaenge:  # passendste offene Ausgangsrechnung (naechster Betrag) zuerst
        e["kandidaten"] = sorted(offene_ausgang, key=lambda r: abs(abs(r["brutto"]) - e["betrag"]))
    gedeckt = {}
    for bid, k in karten.items():
        for t in k["tage"]:
            gedeckt[t] = bid
    bank_datum = {b["id"]: b["datum"] for b in db().execute("SELECT id, datum FROM bank")}

    def dmy(iso):
        return f"{iso[8:10]}.{iso[5:7]}.{iso[:4]}"
    credit_offen = [dict(kasse=dmy(t), betrag=v, bank="noch nicht eingegangen")
                    for t, v in sorted(kartentage().items(), reverse=True)
                    if t not in gedeckt and t >= start and (not monat or t[:7] == monat)]
    credit_ok = [dict(kasse=k["kasse"], betrag=k["betrag"], bank="Gutschrift vom " + dmy(bank_datum[bid]))
                 for bid, k in sorted(karten.items(), key=lambda x: x[1]["dat"], reverse=True)
                 if k["kasse"] and k["dat"] >= start and (not monat or k["dat"][:7] == monat)]
    offene_eingang = db().execute("SELECT rechnungsnr, lieferant, brutto, datum FROM rechnungen WHERE belegart=? AND rechnungsnr<>'' "
                                  "AND COALESCE(zahlung,'offen')<>'bezahlt' ORDER BY datum DESC", (EINGANG,)).fetchall()
    for b in ohne:  # passendste Rechnung (naechster Betrag) zuerst
        b["kandidaten"] = sorted(offene_eingang, key=lambda r: abs(abs(r["brutto"] or 0) - abs(b["betrag"])))
    manuell_liste = [dict(r) for r in db().execute(
        "SELECT b.id, b.datum, b.name, b.betrag, z.rechnungsnr FROM bank_zuordnung z JOIN bank b ON b.id=z.bank_id "
        "ORDER BY b.datum DESC, b.id DESC")]
    kontrolliert = settings().get("bank_kontrolliert") or ""
    kontrolliert_text = settings().get("bank_kontrolliert_text") or ""
    neueste = db().execute("SELECT MAX(datum) FROM bank").fetchone()[0] or ""
    neu_seit = db().execute("SELECT COUNT(*) FROM bank WHERE datum>?", (kontrolliert,)).fetchone()[0] if kontrolliert else 0
    return page(BANK, vorgemerkt=vorgemerkte_zahlungen(offene_liste), eingaenge=eingaenge, eingaenge_summe=sum(e["betrag"] for e in eingaenge), kontrolliert=kontrolliert, kontrolliert_text=kontrolliert_text, neueste_buchung=f"{neueste[8:]}.{neueste[5:7]}.{neueste[:4]}" if neueste else "-",
                neu_seit_kontrolle=neu_seit, monat=monat, summen=summen, info=info, skonto_liste=skonto_offen(), manuell_liste=manuell_liste,
                credit_offen=credit_offen, credit_offen_summe=sum(c["betrag"] for c in credit_offen),
                credit_ok=credit_ok, credit_ok_summe=sum(c["betrag"] for c in credit_ok),
                offene_liste=offene_liste, offene_summe=sum(abs(r["brutto"] or 0) for r in offene_liste),
                bezahlte_liste=bezahlte_liste, bezahlte_summe=sum(abs(r["brutto"] or 0) for r in bezahlte_liste), ohne=ohne,
                ohne_summe=sum(abs(b["betrag"]) for b in ohne), ignoriert=ignoriert,
                bank_n=db().execute("SELECT COUNT(*) FROM bank").fetchone()[0], zurueck=request.full_path.rstrip("?"))


@app.route("/aktualisieren", methods=["POST"])
def aktualisieren():
    """Aktualisieren-Knopf fuer jede Seite: Eingang einlesen, unfertige Belege neu pruefen, Zahlungen neu abgleichen, zurueck zur Seite."""
    n = eingang_einlesen()
    neu_pruefen()
    zahlungen_synchronisieren()
    flash(f"{n} neue Dateien eingelesen, alles aktualisiert." if n else "Keine neuen Dateien - alles aktualisiert.")
    ziel = request.form.get("zurueck", "")
    return redirect(ziel if ziel.startswith("/") and not ziel.startswith("//") else url_for("index"))


@app.route("/bank/aktualisieren", methods=["POST"])
def bank_aktualisieren():
    """Liest neue Dateien (Rechnungen, Kontoauszuege, Kassenbuecher) aus dem Eingangsordner und gleicht neu ab."""
    n = eingang_einlesen()
    neu_pruefen()  # unfertige Belege (z. B. Lieferant neu in der Liste) erneut zuordnen
    zahlungen_synchronisieren()
    flash(f"{n} neue Dateien eingelesen, Abgleich aktualisiert." if n else "Keine neuen Dateien - Abgleich aktualisiert.")
    monat = request.form.get("monat", "")
    return redirect(url_for("bank_seite", monat=monat) if monat else url_for("bank_seite"))


@app.route("/bank/kontrolliert", methods=["POST"])
def bank_kontrolliert_speichern():
    """Merkt sich, bis zu welcher Buchung der Kontoauszug zuletzt kontrolliert wurde."""
    if request.form.get("heute"):
        datum = db().execute("SELECT MAX(datum) FROM bank").fetchone()[0] or ""
    else:
        datum = request.form.get("datum", "").strip()
    db().execute("INSERT OR REPLACE INTO settings(k,v) VALUES('bank_kontrolliert',?)", (datum,))
    db().execute("INSERT OR REPLACE INTO settings(k,v) VALUES('bank_kontrolliert_text',?)", (request.form.get("buchung_text", "").strip()[:300],))
    db().commit()
    flash("Kontrolldatum gespeichert.")
    ziel = request.form.get("zurueck", "")
    return redirect(ziel if ziel.startswith("/bank") else url_for("bank_seite"))


@app.route("/bank/zuordnen", methods=["POST"])
def bank_zuordnen():
    """Bankausgang per Klick einer vorhandenen Eingangsrechnung zuordnen (zaehlt als Zahlung dieser Rechnung)."""
    bid = request.form.get("bank_id", type=int)
    nr = request.form.get("rechnungsnr", "").strip()
    if bid and nr:
        db().execute("INSERT OR REPLACE INTO bank_zuordnung(bank_id, rechnungsnr) VALUES(?,?)", (bid, nr))
        db().commit()
        zahlungen_synchronisieren()
        flash(f"Bankbuchung der Rechnung {nr} zugeordnet.")
    ziel = request.form.get("zurueck", "")
    return redirect(ziel if ziel.startswith("/bank") else url_for("bank_seite"))


@app.route("/bank/zuordnung-loesen", methods=["POST"])
def bank_zuordnung_loesen():
    bid = request.form.get("bank_id", type=int)
    if bid:
        db().execute("DELETE FROM bank_zuordnung WHERE bank_id=?", (bid,))
        db().commit()
        zahlungen_synchronisieren()
        flash("Zuordnung gelöst.")
    ziel = request.form.get("zurueck", "")
    return redirect(ziel if ziel.startswith("/bank") else url_for("bank_seite"))


@app.route("/bank/ignorieren", methods=["POST"])
def bank_ignorieren():
    bid = request.form.get("bank_id", type=int)
    if bid:
        if request.form.get("aufheben"):
            db().execute("DELETE FROM bank_ignoriert WHERE bank_id=?", (bid,))
        else:
            db().execute("INSERT OR REPLACE INTO bank_ignoriert(bank_id, grund) VALUES(?,?)",
                         (bid, request.form.get("grund", "").strip()))
        db().commit()
    ziel = request.form.get("zurueck", "")
    return redirect(ziel if ziel.startswith("/bank") else url_for("bank_seite"))


# ---------------------------------------------------------------- Monatsunterlagen
MONAT = """
<form class=card method=get><label>Monat</label>
<input type=month name=m value="{{m}}" onchange="this.form.submit()" style="width:auto"></form>
<form method=post enctype=multipart/form-data class=card>
<h2>Monatsunterlagen {{m}}</h2><input type=hidden name=m value="{{m}}">
<table><tr><th>Belegart</th><th>Vorhanden</th><th>Hochladen (mehrere Dateien möglich)</th></tr>
{% for b in BELEGARTEN %}<tr><td>{{b}}</td>
<td>{% if anzahl.get(b) %}<b style="color:#047857">&#10003; {{anzahl[b]}}</b>{% else %}<span style="color:#b45309">fehlt</span>{% endif %}</td>
<td><input type=file name="f{{loop.index0}}" multiple accept=".pdf,.jpg,.jpeg,.png,.tif,.tiff"></td></tr>{% endfor %}</table>
<p><button>Hochladen</button> <a class="btn sek" href="{{url_for('index',monat=m)}}">Belege dieses Monats anzeigen</a></p>
</form>
<form method=post action="{{url_for('daten_pruefen')}}" class=card><input type=hidden name=m value="{{m}}">
<small>Ein Beleg gehört in den Monat seines <b>Rechnungsdatums</b>. Falsch eingelesene Daten (z. B. Einlesedatum statt Rechnungsdatum)
kannst du hier aus den PDFs neu lesen lassen.</small> <button class=sek>Rechnungsdaten prüfen</button></form>
<form method=post action="{{url_for('paket')}}" class=card>
<h2>Monatspaket für Unternehmen online</h2><input type=hidden name=m value="{{m}}">
<p>Legt für {{m}} <b>vier Ordner</b> an, passend zu den Belegtypen in DATEV „Upload online“. Darin liegen die
<b>einzelnen PDFs</b> mit dem Dateinamen wie hochgeladen (E-Rechnungen mit XML-Anhang unverändert):</p>
<ul style="margin:0 0 10px 18px"><li><code>1_Rechnungseingang</code> &ndash; Rechnungseingänge, JURA-Lastschriftavis</li>
<li><code>2_Rechnungsausgang</code> &ndash; Service, Verkauf, eBay, WERTGARANTIE-Gutschrift</li>
<li><code>3_Kassenbuch</code> &ndash; Kassenbuch, je Kassentag ein PDF</li>
<li><code>4_Sonstige</code> &ndash; WERTGARANTIE-Schadenabrechnung</li></ul>
<p>Jeden Ordner lädst du einmal in den passenden Belegtyp hoch. Kassenjournal, Primanota und Rechnungsausgangsliste
müssen laut Steuerbüro <b>nicht</b> hochgeladen werden; die App liest sie weiter für den Abgleich ein.</p>
<button>Monatspaket erstellen &amp; Ordner öffnen</button></form>
<form class=card style="background:none;padding:0"><small>Pro Datei entsteht ein Beleg mit Datum = Monatsende. Rechnungseingänge mit Beträgen besser über „+ Neue Rechnung“ erfassen.</small>
</form>"""


@app.route("/monat", methods=["GET", "POST"])
def monat():
    m = request.values.get("m") or date.today().strftime("%Y-%m")
    if request.method == "POST":
        jahr, mon = int(m[:4]), int(m[5:7])
        ende = (date(jahr + (mon == 12), mon % 12 + 1, 1) - date.resolution).isoformat()
        n = 0
        liste_hochgeladen = False
        doppelt = []
        for i, b in enumerate(BELEGARTEN):
            for up in request.files.getlist(f"f{i}"):
                if not up.filename:
                    continue
                ext = Path(up.filename).suffix.lower()
                if ext not in ERLAUBT:
                    flash(f"{up.filename}: Dateityp nicht erlaubt.")
                    continue
                daten = up.read()
                dh = hashlib.sha1(daten).hexdigest()
                dup = db().execute("SELECT rechnungsnr, lieferant, datum FROM rechnungen WHERE hash=?", (dh,)).fetchone()
                if dup:
                    doppelt.append(f"{up.filename} (= {dup['rechnungsnr'] or dup['lieferant']} vom {dup['datum']})")
                    continue
                name = f"{uuid.uuid4().hex}{ext}"
                (BELEGE / name).write_bytes(daten)
                datum, nr, brutto, satz = ende, "", 0, 0
                kunde = b
                if b in AUSGANG_RECHNUNGEN and ext == ".pdf":
                    text = pdf_text(BELEGE / name)
                    datum, nr = finde_datum(text, ende), finde_nummer(text)
                    be = finde_endsumme(text)
                    if be is not None:
                        brutto, satz = be, finde_ausgang_satz(text)
                        if ist_storno(text):
                            brutto = -abs(brutto)
                    ex = lese_erechnung(BELEGE / name)
                    if ex:
                        datum, nr = ex["datum"] or datum, ex["nr"] or nr
                        if ex["brutto"] is not None:
                            brutto, satz = ex["brutto"], ex["satz"]
                        kunde = ex["kaeufer"] or b
                cur = db().execute("INSERT INTO rechnungen(datum,lieferant,rechnungsnr,brutto,mwst_satz,kategorie,"
                             "konto,status,notiz,datei,guid,angelegt,belegart) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (datum, kunde, nr, brutto, satz, "Sonstiges", "", "noch nicht gesendet", Path(up.filename).name, name,
                              str(uuid.uuid4()), datetime.now().isoformat(timespec="seconds"), b))
                db().execute("UPDATE rechnungen SET hash=? WHERE id=?", (dh, cur.lastrowid))
                n += 1
                liste_hochgeladen = liste_hochgeladen or b == "Rechnungsausgangliste"
        db().commit()
        flash(f"{n} Dateien gespeichert.")
        if doppelt:
            flash("Doppelt, nicht erneut gespeichert: " + "; ".join(doppelt))
        if liste_hochgeladen:
            fehlt, anzahl = fehlende_ausgangsrechnungen()
            flash(f"Rechnungsausgangsliste abgeglichen: {anzahl} Rechnungen, "
                  + (f"{len(fehlt)} fehlen noch." if fehlt else "alle vorhanden."))
            return redirect(url_for("abgleich"))
        return redirect(url_for("monat", m=m))
    anzahl = {r["belegart"]: r["n"] for r in db().execute(
        "SELECT belegart, COUNT(*) n FROM rechnungen WHERE substr(datum,1,7)=? GROUP BY belegart", (m,))}
    return page(MONAT, m=m, BELEGARTEN=BELEGARTEN, anzahl=anzahl)


def _in_pdf(w, pfad):
    """Hängt PDF-Seiten bzw. ein Bild als PDF-Seite an den Writer an."""
    if pfad.suffix.lower() == ".pdf":
        w.append(str(pfad))
        return
    img = Image.open(pfad)
    if getattr(img, "n_frames", 1) > 1:  # mehrseitiges TIFF
        frames = []
        for i in range(img.n_frames):
            img.seek(i)
            frames.append(img.convert("RGB").copy())
    else:
        frames = [img.convert("RGB")]
    buf = io.BytesIO()
    frames[0].save(buf, "PDF", save_all=True, append_images=frames[1:], resolution=150)
    buf.seek(0)
    w.append(buf)


@app.route("/monat/daten-pruefen", methods=["POST"])
def daten_pruefen():
    """Liest bei Eingangs-/Ausgangsrechnungen das beschriftete Rechnungsdatum neu aus dem PDF (Monatszuordnung!)."""
    korrigiert = []
    for r in db().execute("SELECT id, datum, lieferant, rechnungsnr, datei, belegart FROM rechnungen WHERE datei IS NOT NULL "
                          "AND belegart IN (?,?,?,?)", (EINGANG, "Rechnungsausgang Service", "Rechnungsausgang Verkauf",
                                                         "Nicht zugeordnet")).fetchall():
        pfad = BELEGE / r["datei"]
        if not pfad.exists():
            continue
        ex = lese_erechnung(pfad)
        d = (ex["datum"] if ex and ex["datum"] else "") or finde_rechnungsdatum(pdf_text(pfad))
        if d and d != r["datum"]:
            db().execute("UPDATE rechnungen SET datum=?, skonto_v2=NULL WHERE id=?", (d, r["id"]))
            korrigiert.append(f'{r["rechnungsnr"] or r["lieferant"]}: {r["datum"]} \u2192 {d}')
    db().commit()
    flash("Rechnungsdatum korrigiert bei " + str(len(korrigiert)) + " Belegen: " + "; ".join(korrigiert)
          if korrigiert else "Alle Rechnungsdaten stimmen mit den Belegen überein.")
    return redirect(url_for("monat", m=request.form.get("m", "")))


PAKET_ORDNER = (  # DATEV Unternehmen online / Upload online: vier Belegtypen = vier Ordner, je Ordner einmal hochladen
    ("1_Rechnungseingang", (EINGANG, LAVIS)),
    ("2_Rechnungsausgang", ("Rechnungsausgang Service", "Rechnungsausgang Verkauf", "Rechnungsausgang eBay", WG_GUTSCHRIFT)),
    ("4_Sonstige", (WG_AVIS,)),
)
# Ins Paket kommt das Kassenbuch je Tag (Ordner 3_Kassenbuch). Kassenjournal, Primanota und Rechnungsausgangsliste muessen laut
# Steuerbuero nicht mehr hochgeladen werden: sie bleiben in der App (Zahlungsabgleich, Fehlende-Rechnungen-Pruefung).


def kassenbuch_je_tag(m):
    """{Datum: (Dokument-ID, Datei, [Seiten])} fuer den Monat: nur die KASSENBUCH-Seiten, auch wenn ein PDF mehrere Tage
    enthaelt (Sa + Mo). Bei mehreren Ausdrucken desselben Tages zaehlt der zuletzt eingelesene."""
    tage = {}
    for r in db().execute("SELECT id, datei FROM rechnungen WHERE belegart='Kassenbuch' AND datei IS NOT NULL ORDER BY id").fetchall():
        pfad = BELEGE / r["datei"]
        if not pfad.exists() or pfad.suffix.lower() != ".pdf":
            continue
        eigene, datum = {}, None
        for i, text in enumerate(_seiten_texte(pfad)):
            if "KASSENJOURNAL" in text:
                datum = None
                continue
            d = re.search(r"Datum:?\s*(\d{2})\.(\d{2})\.(\d{4})", text)
            if "KASSENBUCH" in text and d:
                datum = f"{d.group(3)}-{d.group(2)}-{d.group(1)}"
            if datum:  # Folgeseiten ohne eigenes Datum gehoeren zum selben Tag
                eigene.setdefault(datum, []).append(i)
        for tag, seiten in eigene.items():
            if tag[:7] == m:
                tage[tag] = (r["id"], pfad, seiten)
    return dict(sorted(tage.items()))


def kassenbuch_exportieren(m, ordner):
    """Schreibt je Kassentag ein PDF 'Kassenbuch_JJJJ-MM-TT.pdf'. Gibt ({Datum: ...}) zurueck."""
    import pymupdf
    tage = kassenbuch_je_tag(m)
    if tage:
        ordner.mkdir(exist_ok=True)
    for tag, (_, pfad, seiten) in tage.items():
        with pymupdf.open(pfad) as quelle, pymupdf.open() as neu:
            for i in seiten:
                neu.insert_pdf(quelle, from_page=i, to_page=i)
            neu.save(str(ordner / f"Kassenbuch_{tag}.pdf"), garbage=3, deflate=True)
    return tage


@app.route("/monat/paket", methods=["POST"])
def paket():
    """Monatspaket fuer DATEV Upload online: vier Ordner (Rechnungseingang, Rechnungsausgang, Kasse, Sonstige), darin die
    einzelnen Original-PDFs mit dem Dateinamen wie hochgeladen."""
    m = request.form["m"]
    ziel = PAKETE / m
    if ziel.exists():
        shutil.rmtree(ziel)  # eigener Ausgabeordner: alte Staende (Sammel-PDFs etc.) wegraeumen
    ziel.mkdir(parents=True)
    kassenbuch_benennen()
    fertig = []
    jetzt = datetime.now().isoformat(timespec="seconds")
    for ordnername, arten in PAKET_ORDNER:
        rows = db().execute("SELECT * FROM rechnungen WHERE substr(datum,1,7)=? AND belegart IN (" + ",".join("?" * len(arten)) +
                            ") AND datei IS NOT NULL ORDER BY datum, id", (m,) + arten).fetchall()
        if not rows:
            continue
        ordner = ziel / ordnername
        ordner.mkdir()
        benutzt = set()
        for r in rows:
            ext = Path(r["datei"]).suffix
            nr = (r["rechnungsnr"] or "").strip()
            name = (r["notiz"] or "").split(" | ")[0].strip()  # sonst: Dateiname wie hochgeladen
            art_slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", r["belegart"])
            if nr and ordnername == "2_Rechnungsausgang":  # Ausgang (auch eBay): Monat_Belegart_Rechnungsnummer
                name = f"{m}_{art_slug}_{nr}" + ("_Storno" if (r["brutto"] or 0) < 0 or "storno" in (r["notiz"] or "").lower() else "")
            elif nr and ordnername == "1_Rechnungseingang":  # Eingang: Monat_Belegart_Lieferant_Rechnungsnummer
                name = f"{m}_Rechnungseingang_" + re.sub(r"\s+", "_", (r["lieferant"] or "").strip())[:40] + "_" + nr
            if r["belegart"] == LAVIS:
                name = f'{r["datum"]}_Lastschriftavis_Jura'
            if not name:
                name = f'{r["datum"]}_{r["lieferant"]}_{r["rechnungsnr"] or r["id"]}'
            if not Path(name).suffix.lower() == ext.lower():
                name += ext
            name = re.sub(r'[\\/:*?"<>|]+', "_", name)
            if name.lower() in benutzt:
                name = f"{Path(name).stem}_{r['id']}{Path(name).suffix}"
            benutzt.add(name.lower())
            shutil.copy2(BELEGE / r["datei"], ordner / name)
            db().execute("UPDATE rechnungen SET status='an DATEV gesendet', gesendet=? WHERE id=?", (jetzt, r["id"]))
        if ordnername == "2_Rechnungsausgang":  # Bestelluebersichten des Monats neben die zugehoerige Rechnung legen
            pdf_namen = {}
            for r in rows:
                pdf_namen.setdefault(r["rechnungsnr"], None)
            for b in db().execute("SELECT * FROM rechnungen WHERE substr(datum,1,7)=? AND belegart=? AND datei IS NOT NULL "
                                  "ORDER BY datum, id", (m, BESTELLUEBERSICHT)).fetchall():
                kunde = re.sub(r"[^A-Za-z0-9ÄÖÜäöüß_.-]+", "_", b["lieferant"] or "Kunde")
                inv = db().execute("SELECT belegart FROM rechnungen WHERE rechnungsnr=? AND belegart IN (?,?)",
                                   (b["zu_rechnung"] or "", AUSGANG_RECHNUNGEN[0], AUSGANG_RECHNUNGEN[1])).fetchone()
                if b["zu_rechnung"] and inv:  # neben der Rechnung: <Monat>_<Belegart>_<Nr>_Bestelluebersicht.pdf
                    name = f"{m}_{re.sub(r'[^A-Za-z0-9_.-]+', '_', inv['belegart'])}_{b['zu_rechnung']}_Bestelluebersicht.pdf"
                else:
                    name = f"{m}_Bestelluebersicht_{(b['rechnungsnr'] or '').replace(' ', '_')}_{kunde}.pdf"
                name = re.sub(r'[\\/:*?"<>|]+', "_", name)
                if name.lower() in benutzt:
                    name = f"{Path(name).stem}_{b['id']}.pdf"
                benutzt.add(name.lower())
                shutil.copy2(BELEGE / b["datei"], ordner / name)
                db().execute("UPDATE rechnungen SET status='an DATEV gesendet', gesendet=? WHERE id=?", (jetzt, b["id"]))
                rows.append(b)
        fertig.append(f"{ordnername} ({len(rows)} PDFs)")
    tage = kassenbuch_exportieren(m, ziel / "3_Kassenbuch")
    if tage:
        for doc_id, _, _ in tage.values():
            db().execute("UPDATE rechnungen SET status='an DATEV gesendet', gesendet=? WHERE id=?", (jetzt, doc_id))
        fertig.append(f"3_Kassenbuch ({len(tage)} Tage)")
        fertig.sort()
    db().commit()
    unklar = db().execute("SELECT COUNT(*) FROM rechnungen WHERE substr(datum,1,7)=? AND belegart=?", (m, UNKLAR)).fetchone()[0]
    if unklar:
        flash(f"Achtung: {unklar} Belege dieses Monats sind noch „Nicht zugeordnet“ und nicht im Paket.")
    flash("Erstellt: " + (", ".join(fertig) if fertig else "nichts – für diesen Monat liegen keine Belege vor.") + f" → {ziel}")
    if fertig and hasattr(os, "startfile"):
        os.startfile(ziel)
    return redirect(url_for("monat", m=m))


# ---------------------------------------------------------------- DATEV-Export
def _betrag(x):
    return f"{x:.2f}".replace(".", ",")


def buchungsstapel_csv(rows, s):
    """DATEV-Format 'Buchungsstapel' (EXTF, Version 700 / Format 21), nur Spalten 1-20."""
    jetzt = datetime.now().strftime("%Y%m%d%H%M%S") + "000"
    daten = sorted(r["datum"] for r in rows)
    von, bis = daten[0].replace("-", ""), daten[-1].replace("-", "")
    wj = (s["wj_beginn"] or f"{date.today().year}-01-01").replace("-", "")
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", quoting=csv.QUOTE_NONNUMERIC, lineterminator="\r\n")
    # Kopfzeile: Zahlen ohne Anführungszeichen -> manuell schreiben
    q = lambda t: f'"{t}"'
    out.write(";".join([q("EXTF"), "700", "21", q("Buchungsstapel"), "13", jetzt, "", q("RE"), q(""), q(""),
                        s["beraternr"], s["mandantennr"], wj, s["sachkontenlaenge"], von, bis,
                        q("Eingangsrechnungen"), q(s["diktatkuerzel"]), "1", "0", "0", q("EUR")]) + "\r\n")
    spalten = ["Umsatz (ohne Soll/Haben-Kz)", "Soll/Haben-Kennzeichen", "WKZ Umsatz", "Kurs",
               "Basis-Umsatz", "WKZ Basis-Umsatz", "Konto", "Gegenkonto (ohne BU-Schlüssel)",
               "BU-Schlüssel", "Belegdatum", "Belegfeld 1", "Belegfeld 2", "Skonto", "Buchungstext",
               "Postensperre", "Diverse Adressnummer", "Geschäftspartnerbank", "Sachverhalt",
               "Zinssperre", "Beleglink"]
    out.write(";".join(spalten) + "\r\n")
    for r in rows:
        d = datetime.strptime(r["datum"], "%Y-%m-%d")
        bu = {19: "9", 7: "8"}.get(int(r["mwst_satz"]), "")
        text = f'{r["lieferant"]} {r["rechnungsnr"] or ""}'.strip()[:60].replace('"', "'")
        link = f'BEDI "{r["guid"]}"' if r["datei"] else ""
        felder = [_betrag(abs(r["brutto"])), "H" if r["brutto"] < 0 else "S", "EUR", "", "", "", r["konto"] or KATEGORIEN.get(r["kategorie"], "4980"), s["gegenkonto"], bu,
                  d.strftime("%d%m"), (r["rechnungsnr"] or "").replace('"', "")[:36], "", "", text,
                  "", "", "", "", "", link]
        zahl = {0, 3, 4, 6, 7, 8, 9}
        out.write(";".join(v if (i in zahl or v == "") else '"' + v.replace('"', '""') + '"'
                           for i, v in enumerate(felder)) + "\r\n")
    return out.getvalue().encode("cp1252", errors="replace")


def document_xml(rows):
    """document.xml für den Beleg-Import (DATEV Belegbilderservice, Schema v05.0)."""
    jetzt = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    docs = []
    for r in rows:
        if not r["datei"]:
            continue
        docs.append(f'<document guid="{r["guid"]}"><extension xsi:type="File" name="{r["datei"]}"/>'
                    f'</document>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<archive xmlns="http://xml.datev.de/bedi/tps/document/v05.0" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            'xsi:schemaLocation="http://xml.datev.de/bedi/tps/document/v05.0 Document_v050.xsd" '
            f'version="5.0" generatingSystem="Rechnungen-App"><header><date>{jetzt}</date></header>'
            f'<content>{"".join(docs)}</content></archive>').encode("utf-8")


def _markiere(ids):
    jetzt = datetime.now().isoformat(timespec="seconds")
    for i in ids:
        db().execute("UPDATE rechnungen SET status='an DATEV gesendet', gesendet=? WHERE id=?", (jetzt, i))
    db().commit()


@app.route("/export", methods=["POST"])
def export():
    ids = [int(i) for i in request.form.getlist("ids")]
    if not ids:
        flash("Keine Rechnungen markiert.")
        return redirect(url_for("index"))
    s = settings()
    if request.form.get("aktion") == "mail":
        return _mailen(ids, s)
    if not (s["beraternr"] and s["mandantennr"]):
        flash("Bitte zuerst Berater- und Mandantennummer in den Einstellungen eintragen.")
        return redirect(url_for("einstellungen"))
    rows = [lade(i) for i in ids]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        buch = [r for r in rows if r["belegart"] == EINGANG and r["brutto"]]
        if buch:
            z.writestr(f"EXTF_Buchungsstapel_{date.today():%Y%m%d}.csv", buchungsstapel_csv(buch, s))
        z.writestr("document.xml", document_xml(rows))
        for r in rows:
            if r["datei"]:
                z.write(BELEGE / r["datei"], r["datei"])
        z.writestr("Uebersicht.txt", "\n".join(
            f'{r["datei"] or "-"}\t{r["datum"]}\t{r["belegart"]}\t{r["lieferant"]}' for r in rows))
    _markiere(ids)
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"DATEV_Export_{date.today():%Y%m%d}.zip")


def _mailen(ids, s):
    if not (s["datev_mail"] and s["smtp_host"] and s["absender"]):
        flash("Bitte Belege-Mail-Adresse, Absender und SMTP-Server in den Einstellungen eintragen.")
        return redirect(url_for("einstellungen"))
    gesendet, fehlt = [], 0
    try:
        with smtplib.SMTP(s["smtp_host"], int(s["smtp_port"] or 587), timeout=30) as smtp:
            smtp.starttls()
            if s["smtp_user"]:
                smtp.login(s["smtp_user"], s["smtp_pass"])
            for i in ids:
                r = lade(i)
                if not r["datei"]:
                    fehlt += 1
                    continue
                m = EmailMessage()
                m["From"], m["To"] = s["absender"], s["datev_mail"]
                m["Subject"] = f'Beleg {r["lieferant"]} {r["rechnungsnr"] or ""}'.strip()
                m.set_content("Eingangsrechnung zur Buchung.")
                p = BELEGE / r["datei"]
                ext = p.suffix.lower()
                mt = "application/pdf" if ext == ".pdf" else "image/" + ext.strip(".").replace("jpg", "jpeg")
                name = secure_filename(f'{r["datum"]}_{r["lieferant"]}_{r["rechnungsnr"] or r["id"]}{ext}')
                m.add_attachment(p.read_bytes(), maintype=mt.split("/")[0], subtype=mt.split("/")[1],
                                 filename=name)
                smtp.send_message(m)
                gesendet.append(i)
    except Exception as e:  # noqa: BLE001
        _markiere(gesendet)
        flash(f"Mailversand abgebrochen nach {len(gesendet)} Belegen: {e}")
        return redirect(url_for("index"))
    _markiere(gesendet)
    flash(f"{len(gesendet)} Belege gesendet" + (f", {fehlt} ohne Datei übersprungen." if fehlt else "."))
    return redirect(url_for("index"))


if __name__ == "__main__":
    init_db()
    try:
        Path(STANDARD_ORDNER).mkdir(parents=True, exist_ok=True)
    except OSError:
        print("Eingangsordner nicht erreichbar:", STANDARD_ORDNER)
    threading.Thread(target=_waechter, daemon=True).start()
    app.run(host="127.0.0.1", port=5055, debug=False)
