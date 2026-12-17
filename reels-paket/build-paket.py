"""Baut das Instagram-Reel-Paket (1080x1920, MP4, 16-23 s) im Design des JB-Social-Media-Pakets
(weisser Grund, Logo-Kopf mit Telefon, graue Leiste mit Fortschrittsstrich, Kennzahl-Kacheln, Haekchenliste, Abschluss mit Buttons).
Aufruf: python build-paket.py [name|nr ...]   (ohne Angabe: alle).  Ergebnis: reels-paket/out/<nr>-<name>.mp4
Texte stammen von den Seiten der Website (pages-content.json)."""
import json, pathlib, subprocess, sys, imageio_ffmpeg

here = pathlib.Path(__file__).parent.resolve()
edge = r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
for d in ('src', 'frames', 'out'):
    (here / d).mkdir(exist_ok=True)
LOGO = '../../Logo mit text.png'

BEWERBEN = dict(eyebrow='Bewerbung', title='Wir freuen uns auf dich.', button='info@kaffeetechniker.de')
BIETEN = ('Wir bieten', 'Das erwartet dich', ['Einarbeitung und Unterstützung', 'Abwechslungsreiche, interessante Tätigkeit',
                                               'Kurze Entscheidungswege, kollegiales Betriebsklima', 'Zugang zu gutem Kaffee'])

REELS = [
 dict(nr='01', name='kaffee-eigene-roestung', eyebrow='Unser Kaffee', h1='Kaffee aus eigener Röstung',
      sub='Frisch aus der Trommel &ndash; hier in Hofheim-Langenhain.',
      tiles=('Röstung', 'Langsam und schonend', [('12&ndash;20 Min.', 'Trommelröstung in kleinen Chargen'), ('1000 g', 'Beutel mit Aromaventil')]),
      lists=[('Unsere Sorten', 'Frisch im Regal', ['Caffè Crema', 'Espresso', 'Bestes Aroma: 2 bis 4 Wochen nach der Röstung', 'Im Geschäft und im Online-Shop'])],
      cta=dict(eyebrow='Jetzt probieren', title='Frischer Kaffee wartet.')),
 dict(nr='02', name='kaffee-tipps', eyebrow='Kaffee-Tipps', h1='So schmeckt Ihr Kaffee am besten',
      sub='Drei Dinge, die im Vollautomaten den Unterschied machen.',
      tiles=('Richtig dosieren', 'Menge und Mahlgrad', [('7&ndash;11 g', 'Kaffeepulver pro Tasse'), ('98 %', 'der Tasse ist Wasser &ndash; ein Filter lohnt')]),
      lists=[('Richtig lagern', 'So bleibt das Aroma', ['Kühl, dunkel und luftdicht', 'Nicht in Kühlschrank oder Gefrierfach', 'Nur so viel kaufen, wie in 2 bis 4 Wochen getrunken wird', 'Bohnenbehälter nicht randvoll füllen'])],
      cta=dict(eyebrow='Frage zur Maschine?', title='Wir beraten Sie gern.')),
 dict(nr='03', name='tee-sorten', eyebrow='Unser Tee', h1='Lose Teemischungen',
      sub='Nach ostfriesischer Tradition gemischt.',
      tiles=('Unser Sortiment', 'Für jeden Geschmack', [('6', 'Sorten &ndash; von Schwarztee bis Rooibos'), ('6,90 €', 'je Mischung')]),
      lists=[('Unsere Sorten', 'Das gibt es bei uns', ['Earl Grey &ndash; Schwarztee', 'Blütenzeit &ndash; Grüntee', 'Beerenzauber, Rote Liebe, Frische Kraft', 'Erdbeer-Sahne &ndash; Rooibos, koffeinfrei'])],
      cta=dict(eyebrow='Teezeit', title='Im Laden probieren.')),
 dict(nr='04', name='tee-zubereitung', eyebrow='Tee-Tipps', h1='So gelingt die perfekte Tasse',
      sub='Zeit und Temperatur entscheiden.',
      tiles=('Ziehzeit', 'Nicht zu lange!', [('3&ndash;4 Min.', 'Schwarztee, sprudelnd heiß'), ('70&ndash;80 °C', 'Grüntee, 2 bis 3 Minuten')]),
      lists=[('Gut zu wissen', 'Damit er gelingt', ['Früchtetee: kochend, 8 bis 10 Minuten', 'Trocken, dunkel und luftdicht lagern', 'Nicht neben Kaffee oder Gewürzen aufbewahren', 'Grünen Tee nie mit kochendem Wasser aufgießen'])],
      cta=dict(eyebrow='Mehr Tee', title='Kommen Sie vorbei.')),
 dict(nr='05', name='service-dauer-kosten', eyebrow='Reparatur', h1='Wie lange dauert es? Was kostet es?',
      sub='Klare Antworten vom Fachbetrieb.',
      tiles=('Reparaturdauer', 'In der Regel', [('3&ndash;8', 'Arbeitstage'), ('24 Std.', 'Express gegen Aufschlag')]),
      lists=[('Gut zu wissen', 'Was Sie erwartet', ['Kostenvoranschlag bei größeren Defekten', 'Wartung, Reinigung und Abschlusstest inklusive', 'Reparatur erst nach Ihrer Freigabe', 'Detaillierte Rechnung'])],
      cta=dict(eyebrow='Auftragsschein', title='Gleich online vorbereiten.')),
 dict(nr='06', name='wartung', eyebrow='Wartung', h1='Wartung fällig?',
      sub='Professionell in unserer Werkstatt.',
      tiles=('Wie oft?', 'Empfohlene Intervalle', [('2&ndash;3 Jahre', 'im Privathaushalt'), ('1× jährlich', 'gewerblich, mit VDE-Prüfung')]),
      lists=[('Das machen wir', 'Bei jeder Wartung', ['Gründlich entkalken', 'Mahlwerk und Brüheinheit reinigen und fetten', 'Dichtungen und Verschleißteile prüfen', 'Kaffeetemperatur messen und einstellen'])],
      cta=dict(eyebrow='Wartungserinnerung', title='Wir erinnern Sie rechtzeitig.')),
 dict(nr='07', name='frost-nach-der-reparatur', eyebrow='Frostwarnung', h1='Frisch repariert? Nicht im kalten Auto lassen!',
      sub='Nach der Abholung direkt ins Warme.',
      tiles=('Warum?', 'Gefrierendes Wasser', [('9 %', 'dehnt sich beim Gefrieren aus'), ('Stunden', 'bei Zimmertemperatur auftauen')]),
      lists=[('So schützen Sie es', 'Frostschäden vermeiden', ['Nach der Abholung direkt ins Warme', 'Nicht den Tag über im Auto lassen', 'Nach Frost nicht sofort einschalten', 'Tropft es? Ausgeschaltet lassen und melden'])],
      cta=dict(eyebrow='Schaden entstanden?', title='Einfach vorbeibringen.')),
 dict(nr='08', name='reparieren-lohnt-sich', eyebrow='Ratgeber', h1='Reparieren oder neu kaufen?',
      sub='In den allermeisten Fällen lohnt die Reparatur.',
      tiles=('Unsere Erfahrung', 'Ehrlich beraten', [('Meist ja', 'Reparatur ist die bessere Wahl'), ('Offen', 'Beratung auch zum Neukauf')]),
      lists=[('Das fließt ein', 'So entscheiden Sie', ['Reparaturkosten im Verhältnis zum Neupreis', 'Alter, Zählerstand und Zustand', 'Gewünschte Funktionen', 'Bisherige Zufriedenheit'])],
      cta=dict(eyebrow='Reparatur-Check', title='Ursache und Kosten schätzen.')),
 dict(nr='09', name='wertgarantie', eyebrow='Reparaturschutz', h1='Teure Reparatur? Abgesichert!',
      sub='WERTGARANTIE Komplettschutz für Ihre Kaffeemaschine.',
      tiles=('So einfach', 'Direkt auf unserer Website', [('Online', 'Beitrag berechnen und abschließen'), ('Danach', 'greift nach der Gewährleistung')]),
      lists=[('Das ist abgedeckt', 'Wenn es teuer wird', ['Reparaturkosten nach der gesetzlichen Gewährleistung', 'Auch bei unsachgemäßem Gebrauch', 'Wenn die Herstellergarantie nicht mehr einspringt'])],
      cta=dict(eyebrow='Beratung', title='Wir beraten Sie gern.')),
 dict(nr='10', name='laden-besuch', eyebrow='Besuch uns', h1='Komm vorbei!',
      sub='JURA und NIVONA zum Ausprobieren.',
      tiles=('Öffnungszeiten', 'Wir sind für Sie da', [('Mo&ndash;Do', '8:00 &ndash; 16:00 Uhr'), ('Freitag', '8:00 &ndash; 13:00 Uhr')]),
      lists=[('Bei uns findest du', 'Im Ladengeschäft', ['JURA und NIVONA Geräte zum Ausprobieren', 'Pflegeprodukte und Zubehör', 'Kaffee aus eigener Röstung', 'Lose Teemischungen'])],
      cta=dict(eyebrow='Wallauer Straße 4', title='Bis bald in Langenhain!')),
 dict(nr='11', name='job-servicetechniker', eyebrow='Stellenanzeige', h1='Wir suchen dich!',
      sub='Servicetechniker (m/w/d) für unsere Werkstatt.',
      tiles=('Fachbetrieb', 'Mit Tradition', [('1961', 'Gründung als Elektro-Fachbetrieb'), ('1997', 'Spezialisierung auf Kaffeevollautomaten')]),
      lists=[('Deine Aufgaben', 'Das machst du', ['Wartung, Fehlersuche und Reparatur', 'Kundenberatung und Verkauf', 'Serviceannahme']), BIETEN],
      cta=BEWERBEN),
 dict(nr='12', name='job-verkauf-service-annahme', eyebrow='Stellenanzeige', h1='Wir suchen dich!',
      sub='Verkauf, Service-Annahme und Abholung (m/w/d).',
      tiles=('Fachbetrieb', 'Mit Tradition', [('1961', 'Gründung als Elektro-Fachbetrieb'), ('1997', 'Spezialisierung auf Kaffeevollautomaten')]),
      lists=[('Deine Aufgaben', 'Das machst du', ['Kundenberatung und Verkauf', 'Service-Annahme von Geräten', 'Abholung und Ausgabe reparierter Geräte']), BIETEN],
      cta=BEWERBEN),
]

TEMPLATE = r'''<!doctype html>
<html lang="de"><head><meta charset="utf-8">
<style>
*{box-sizing:border-box;margin:0;padding:0}
html,body{width:1080px;height:1920px;overflow:hidden}
body{font-family:Verdana,'DejaVu Sans',Tahoma,sans-serif;color:#2a2a2a;background:#fff;position:relative}
.foot{position:absolute;left:0;right:0;top:1560px;bottom:0;background:#f1f2f7}
.logo{position:absolute;top:248px;left:0;right:0;text-align:center}
.logo img{width:752px}
.tel{position:absolute;top:424px;left:0;right:0;text-align:center;font-size:34px;color:#444}
.tel b{color:#2a2a2a}
.bar{position:absolute;top:470px;left:0;right:0;height:92px;background:#4a4a4a;color:#fff;font-weight:700;font-size:40px;text-align:center;line-height:92px}
.area{position:absolute;top:562px;left:0;right:0;height:998px;display:flex;align-items:center;justify-content:center}
.c{width:900px;text-align:center}
.eb{font-size:30px;font-weight:700;letter-spacing:6px;text-transform:uppercase;color:#334155;margin-bottom:46px;line-height:1.4}
h1{font-size:92px;line-height:1.12;font-weight:700;color:#2a2a2a}
h2{font-size:80px;line-height:1.12;font-weight:700;color:#2a2a2a;margin-bottom:46px}
.sub{font-size:44px;line-height:1.45;color:#555;margin-top:34px}
.tiles{display:flex;gap:18px;margin-top:6px}
.tile{flex:1;background:#f0f1f6;border-top:6px solid #334155;padding:36px 20px 34px;min-height:290px;border-radius:4px}
.tile .n{font-size:84px;font-weight:700;color:#2a2a2a;line-height:1.05;white-space:nowrap}
.tile .l{font-size:32px;line-height:1.3;color:#555;margin-top:16px}
.tile.h{visibility:hidden}
ul{list-style:none;display:inline-block;text-align:left}
li{display:flex;align-items:center;gap:30px;font-size:44px;font-weight:700;line-height:1.3;margin-bottom:38px}
li.h{visibility:hidden}
li svg{flex:0 0 auto;width:64px;height:64px}
.btn{display:inline-block;margin-top:44px;background:#334155;color:#fff;font-weight:700;font-size:46px;padding:28px 64px;border-radius:12px}
.btn2{display:block;width:max-content;margin:30px auto 0;border:3px solid #d3d6de;border-radius:10px;font-weight:700;font-size:46px;padding:22px 60px;background:#fff}
.addr{margin-top:36px;font-size:34px;color:#666}
</style></head><body>
<div class="foot"></div>
<div class="logo"><img src="__LOGO__"></div>
<div class="tel">Rufen Sie uns an: <b>06192 2004363</b></div>
<div class="bar">www.kaffeetechniker.de</div>
<div class="area"><div class="c" id="c"></div></div>
<script>
var C=__CFG__;
var p=(location.hash||'#t').slice(1).split('-'), scene=p[0], n=+p[1]||99;
var el=document.getElementById('c');
var CHK='<svg viewBox="0 0 64 64"><rect width="64" height="64" rx="12" fill="#334155"/><path d="M16 33l11 11 22-24" fill="none" stroke="#fff" stroke-width="7" stroke-linecap="round" stroke-linejoin="round"/></svg>';
function eb(t){return '<div class="eb">'+t+'</div>'}
if(scene==='t'){el.innerHTML=eb(C.eyebrow)+'<h1>'+C.h1+'</h1><div class="sub">'+C.sub+'</div>';}
if(scene==='k'){var T=C.tiles;el.innerHTML=eb(T[0])+'<h2>'+T[1]+'</h2><div class="tiles">'+T[2].map(function(t,i){return '<div class="tile'+(i<n?'':' h')+'"><div class="n">'+t[0]+'</div><div class="l">'+t[1]+'</div></div>'}).join('')+'</div>';}
if(scene[0]==='l'){var Lw=C.lists[+scene.slice(1)];el.innerHTML=eb(Lw[0])+'<h2>'+Lw[1]+'</h2><ul>'+Lw[2].map(function(t,i){return '<li class="'+(i<n?'':'h')+'">'+CHK+'<span>'+t+'</span></li>'}).join('')+'</ul>';}
if(scene==='c'){var K=C.cta;el.innerHTML=eb(K.eyebrow)+'<h1 style="font-size:84px">'+K.title+'</h1><div class="btn">'+(K.button||'www.kaffeetechniker.de')+'</div><div class="btn2">&#9742; 06192 2004363</div><div class="addr">Wallauer Straße 4 &middot; Hofheim-Langenhain</div>';}
/* Kennzahlen auf Kachelbreite verkleinern (alle gleich gross) */
var ns=[].slice.call(document.querySelectorAll('.tile .n')), fs=84;
if(ns.length){var w=ns[0].parentNode.clientWidth-40; ns.forEach(function(x){x.style.fontSize=fs+'px';while(x.scrollWidth>w&&fs>40){fs-=2;x.style.fontSize=fs+'px'}}); ns.forEach(function(x){x.style.fontSize=fs+'px'});}
/* zu hohe Inhalte verkleinern (zoom wirkt auf das Layout) */
var avail=900, h=el.scrollHeight; if(h>avail){el.style.zoom=(avail/h).toFixed(3)}
</script></body></html>
'''


def seq_for(r):
    s = [('t', 3.4)]
    m = len(r['tiles'][2])
    s += [(f'k-{i}', 1.3 if i < m else 2.5) for i in range(1, m + 1)]
    for li, lw in enumerate(r['lists']):
        m = len(lw[2])
        s += [(f'l{li}-{i}', 1.15 if i < m else 2.3) for i in range(1, m + 1)]
    s.append(('c', 3.8))
    return s


def build(r):
    page = here / 'src' / f"{r['nr']}-{r['name']}.html"
    page.write_text(TEMPLATE.replace('__CFG__', json.dumps(r, ensure_ascii=False)).replace('__LOGO__', LOGO), encoding='utf-8')
    seq = seq_for(r)
    fdir = here / 'frames' / r['nr']
    fdir.mkdir(exist_ok=True)
    files = []
    for i, (h, d) in enumerate(seq):
        out = fdir / f'{i:02d}.png'
        subprocess.run([edge, '--headless', '--disable-gpu', '--hide-scrollbars', '--window-size=1080,1920',
                        '--force-device-scale-factor=1', '--virtual-time-budget=3000',
                        f'--screenshot={out}', page.as_uri() + '#' + h],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        files.append((out, d))
    xf = 0.3
    cmd = [ffmpeg, '-y']
    for f, d in files:
        cmd += ['-loop', '1', '-framerate', '30', '-t', f'{d + xf:.2f}', '-i', str(f)]
    total = sum(d for _, d in files)
    cmd += ['-f', 'lavfi', '-i', 'color=c=0x9a9a9a:s=1080x5:r=30', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo']
    n = len(files)
    filt, last, t = [], '[0:v]', 0.0
    for i in range(1, n):
        t += files[i - 1][1]
        o = f'[x{i}]'
        filt.append(f'{last}[{i}:v]xfade=transition=fade:duration={xf}:offset={t:.2f}{o}')
        last = o
    # Fortschrittsstrich am unteren Rand der grauen Leiste (wie im Beispiel)
    filt.append(f"{last}[{n}:v]overlay=x='-W+W*t/{total:.2f}':y=557:shortest=0[v]")
    mp4 = here / 'out' / f"{r['nr']}-{r['name']}.mp4"
    cmd += ['-filter_complex', ';'.join(filt), '-map', '[v]', '-map', f'{n + 1}:a', '-t', f'{total:.2f}', '-c:v', 'libx264',
            '-profile:v', 'high', '-pix_fmt', 'yuv420p', '-crf', '18', '-r', '30', '-c:a', 'aac', '-b:a', '64k',
            '-movflags', '+faststart', str(mp4)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    print('fertig', mp4.name, f'{total:.1f}s', flush=True)


if __name__ == '__main__':
    want = set(sys.argv[1:])
    for r in REELS:
        if not want or r['name'] in want or r['nr'] in want:
            build(r)
