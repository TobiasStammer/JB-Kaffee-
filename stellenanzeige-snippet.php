/* kaffeetechniker.de - Stellenanzeige-Banner auf der Startseite (Servicetechniker m/w/d).
 * Steht ganz oben auf der Startseite (hinter einem ggf. vorhandenen Betriebsferien-Kasten), verlinkt auf /jobs/.
 * Abschalten: Snippet deaktivieren. Einbau: Code Snippets, PHP, front-end (Deploy: scratchpad/stellenanzeige.ps1). */
add_filter( 'the_content', function ( $content ) {
	if ( ! is_front_page() || ! in_the_loop() || ! is_main_query() ) {
		return $content;
	}
	$box = <<<'HTML'
<style>
.kt-job{max-width:980px;margin:0 auto 34px;position:relative;display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:14px 30px;padding:26px 30px;border-radius:16px;background:linear-gradient(135deg,#1f2a3a 0%,#334155 100%);border-left:8px solid #f2a900;box-shadow:0 10px 28px rgba(31,42,58,.30);color:#fff;font-family:'Source Sans 3','Source Sans Pro',system-ui,sans-serif}
.kt-job .ic{flex:0 0 auto;width:96px;height:96px}
.kt-job .t{flex:1 1 360px;min-width:0}
.kt-job .tag{display:inline-block;background:#f2a900;color:#1f2a3a;font:800 12.5px/1 Tahoma,Arial,sans-serif;letter-spacing:.09em;text-transform:uppercase;padding:6px 11px;border-radius:99px;margin-bottom:10px}
.kt-job h2{font-family:Tahoma,Arial,sans-serif;color:#fff;font-size:clamp(26px,4vw,36px);line-height:1.12;margin:0 0 6px}
.kt-job h2 span{color:#f2a900}
.kt-job p{color:#e3e8ef;margin:0 0 16px;font-size:17px;line-height:1.5}
.kt-job .btns{display:flex;flex-wrap:wrap;gap:10px}
.kt-job a.b{display:inline-block;font:700 16px/1 Tahoma,Arial,sans-serif;padding:14px 22px;border-radius:9px;text-decoration:none;border:2px solid #f2a900}
.kt-job a.b1{background:#f2a900;color:#1f2a3a}
.kt-job a.b1:hover{background:#ffc233}
.kt-job a.b2{background:transparent;color:#fff}
.kt-job a.b2:hover{background:rgba(255,255,255,.12)}
.kt-job .tag{animation:ktjob 2.4s ease-in-out infinite}
@keyframes ktjob{0%,100%{transform:scale(1)}50%{transform:scale(1.07)}}
@media(prefers-reduced-motion:reduce){.kt-job .tag{animation:none}}
@media(max-width:560px){.kt-job{padding:20px 18px;margin-bottom:26px;text-align:center}.kt-job .btns{justify-content:center}.kt-job .ic{width:76px;height:76px}.kt-job a.b{flex:1 1 100%;text-align:center}}
</style>
<div class="kt-job" id="stellenanzeige">
<svg class="ic" viewBox="0 0 96 96" aria-hidden="true"><circle cx="48" cy="48" r="46" fill="#f2a900"/><path d="M26 44h38v14c0 9-8 16-19 16s-19-7-19-16z" fill="#1f2a3a"/><path d="M64 48h4c9 0 9 14-3 14" fill="none" stroke="#1f2a3a" stroke-width="5"/><path d="M36 38c-4-4 4-7 0-12M46 38c-4-4 4-7 0-12M56 38c-4-4 4-7 0-12" fill="none" stroke="#1f2a3a" stroke-width="3" stroke-linecap="round"/><rect x="30" y="76" width="30" height="4" rx="2" fill="#1f2a3a"/></svg>
<div class="t">
<span class="tag">Stellenanzeige</span>
<h2>Wir suchen <span>DICH!</span><br>Servicetechniker (m/w/d)</h2>
<p>Verstärkung für unser Werkstatt-Team in Hofheim-Langenhain: Kaffeevollautomaten und Siebträgermaschinen warten und reparieren. Mit Einarbeitung, kollegialem Betriebsklima und gutem Kaffee.</p>
<div class="btns"><a class="b b1" href="/jobs/">Zur Stellenanzeige</a><a class="b b2" href="mailto:info@kaffeetechniker.de?subject=Bewerbung%20Servicetechniker">Jetzt bewerben</a></div>
</div>
</div>
HTML;
	// vor die Begruessung (erster zentrierter 720px-Block); steht ein Betriebsferien-Kasten davor, kommt die Anzeige dahinter
	$pos = strpos( $content, '<div style="max-width:720px;margin:0 auto;text-align:center;' );
	return false === $pos ? $box . $content : substr_replace( $content, $box, $pos, 0 );
}, 100 );
