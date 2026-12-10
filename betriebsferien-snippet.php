/* kaffeetechniker.de - Betriebsferien-Kasten auf der Startseite (Weihnachten 2026/27).
 * Steht ueber der Begruessung und verschwindet ab 04.01.2027 von selbst (Zeitzone der Website).
 * Einbau: Code Snippets, PHP, front-end (Deploy: scratchpad/betriebsferien.ps1). */
add_filter( 'the_content', function ( $content ) {
	if ( ! is_front_page() || ! in_the_loop() || ! is_main_query() || current_time( 'Y-m-d' ) >= '2027-01-04' ) {
		return $content;
	}
	$box = <<<'HTML'
<style>
.kt-ferien{max-width:980px;margin:0 auto 34px;display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:8px 34px;padding:26px 30px;border-radius:16px;background:radial-gradient(circle at 20% 20%,#a8262b 0%,#7c141b 55%,#560c12 100%);border:3px solid #d9b25f;box-shadow:0 10px 28px rgba(86,12,18,.28);color:#fff;text-align:center;font-family:'Source Sans 3','Source Sans Pro',system-ui,sans-serif}
.kt-ferien svg{width:210px;max-width:60%;height:auto;flex:0 0 auto}
.kt-ferien .t{flex:1 1 340px;min-width:0}
.kt-ferien h2{font-family:Tahoma,Arial,sans-serif;color:#f3d58c;font-size:clamp(26px,4vw,36px);line-height:1.15;margin:0 0 10px}
.kt-ferien p{color:#fff;margin:0 0 10px;font-size:17px;line-height:1.5}
.kt-ferien .back{display:inline-block;background:#fff;color:#7c141b;font-weight:700;border-radius:10px;padding:9px 18px;margin:2px 0 12px}
.kt-ferien .gruss{color:#f3d58c;font-style:italic;margin:0}
@media(max-width:560px){.kt-ferien{padding:20px 16px;margin-bottom:26px}.kt-ferien svg{width:170px}}
</style>
<div class="kt-ferien">
<svg viewBox="0 0 220 200" role="img" aria-label="Weihnachtliche Kaffeetasse mit Tannenbaum">
<g stroke="#fff" stroke-width="2" stroke-linecap="round" opacity=".75"><path d="M24 24v18M16 28.5l16 9M16 37.5l16-9"/><path d="M196 18v14M190 21.5l12 7M190 28.5l12-7"/><path d="M104 10v12M99 13l10 6M99 19l10-6"/></g>
<g fill="#fff" opacity=".6"><circle cx="60" cy="18" r="2.2"/><circle cx="150" cy="40" r="2"/><circle cx="14" cy="84" r="2"/><circle cx="208" cy="76" r="2.4"/><circle cx="78" cy="48" r="1.6"/></g>
<path d="M164 40l-24 40h12l-22 34h14l-24 36h88l-24-36h14l-22-34h12z" fill="#2f7a4a"/>
<rect x="157" y="150" width="14" height="22" rx="2" fill="#7a4a2a"/>
<path d="M164 24l4 9 10 1-7.5 7 2 10-8.5-5-8.5 5 2-10-7.5-7 10-1z" fill="#f3d58c"/>
<g fill="#f3d58c"><circle cx="154" cy="82" r="4.5"/><circle cx="180" cy="116" r="4.5"/><circle cx="146" cy="136" r="4.5"/></g>
<g fill="#e8474c"><circle cx="174" cy="90" r="4.5"/><circle cx="153" cy="108" r="4.5"/><circle cx="187" cy="141" r="4.5"/></g>
<g fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round" opacity=".8"><path d="M62 96c-9-10 9-16 0-28"/><path d="M84 96c-9-10 9-16 0-28"/></g>
<path d="M30 108h88v34c0 24-19 38-44 38s-44-14-44-38z" fill="#fff"/>
<path d="M118 118h6c24 0 22 36-8 36" fill="none" stroke="#fff" stroke-width="10"/>
<ellipse cx="74" cy="108" rx="44" ry="8" fill="#e9e2d6"/><ellipse cx="74" cy="109" rx="36" ry="5" fill="#6b3f23"/>
<path d="M74 164c-22-13-20-30-8-30 5 0 8 4 8 7 0-3 3-7 8-7 12 0 14 17-8 30z" fill="#a8262b"/>
<ellipse cx="74" cy="186" rx="62" ry="7" fill="#d9b25f"/>
</svg>
<div class="t">
<h2>Betriebsferien</h2>
<p>Unser Geschäft bleibt von <strong>Donnerstag, 24.12.2026,</strong><br>bis einschließlich <strong>Freitag, 01.01.2027</strong> geschlossen.</p>
<p class="back">Ab Montag, 04.01.2027 sind wir wieder wie gewohnt für Sie da!</p>
<p class="gruss">Wir wünschen Ihnen frohe Weihnachten und einen guten Rutsch ins neue Jahr 2027!</p>
</div>
</div>
HTML;
	// vor die Begruessung (erster zentrierter 720px-Block) setzen, sonst ganz nach oben
	$pos = strpos( $content, '<div style="max-width:720px;margin:0 auto;text-align:center;' );
	return false === $pos ? $box . $content : substr_replace( $content, $box, $pos, 0 );
}, 99 );
