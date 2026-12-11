/* kaffeetechniker.de - Mitarbeiter-Portal (Web-App): Putzplan + eigene Arbeitszeit-Uebersicht.
 * Adresse: /mitarbeiter/?k=<geheimer Schluessel>  (Link im Backend: Zeiterfassung -> Mitarbeiter-Portal).
 * Anmeldung: Name + derselbe Code wie am Zeiterfassungs-Tablet. Jeder sieht nur seine eigenen Zeiten.
 * Setzt das Zeiterfassungs-Snippet voraus (Mitarbeiter, Codes, Buchungen). Eigene Tabelle: kt_ma_putz.
 * Einbau: Code Snippets, PHP, "Ueberall ausfuehren" (Deploy: deploy-mitarbeiter-portal.ps1). */
define( 'KT_MA_SLUG', 'mitarbeiter' );
define( 'KT_MA_DAYS', 14 ); // so lange bleibt man angemeldet

function kt_ma_table() {
	global $wpdb;
	return $wpdb->prefix . 'kt_ma_putz';
}

function kt_ma_daily() {
	return array( 'd1' => 'Vorführgeräte pflegen', 'd2' => 'Geräte sauber halten', 'd3' => 'Wassertank voll?', 'd4' => 'Bohnen voll?', 'd5' => 'Trester leer?', 'd6' => 'Saugen (bei Bedarf)' );
}

function kt_ma_friday() {
	return array( 'f1' => 'Geräte abstauben', 'f2' => 'Oberflächen abstauben', 'f3' => 'Saugen und nass wischen', 'f4' => 'Mülleimer und Gelben Sack leeren', 'f5' => 'Putzlappen ausschütteln und einpacken' );
}

function kt_ma_key() {
	$k = get_option( 'kt_ma_key' );
	if ( ! is_string( $k ) || strlen( $k ) < 20 ) {
		$k = wp_generate_password( 28, false, false );
		update_option( 'kt_ma_key', $k, false );
	}
	return $k;
}

function kt_ma_key_ok( $k ) {
	return is_string( $k ) && $k !== '' && hash_equals( kt_ma_key(), $k );
}

add_action( 'init', function () {
	if ( get_option( 'kt_ma_db' ) === '1' ) {
		return;
	}
	global $wpdb;
	require_once ABSPATH . 'wp-admin/includes/upgrade.php';
	dbDelta( 'CREATE TABLE ' . kt_ma_table() . " (
  id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  week char(7) NOT NULL,
  task varchar(8) NOT NULL,
  day tinyint(1) NOT NULL DEFAULT 0,
  staff_id bigint(20) unsigned NOT NULL,
  ts datetime NOT NULL,
  PRIMARY KEY  (id),
  UNIQUE KEY slot (week,task,day)
) " . $wpdb->get_charset_collate() . ';' );
	update_option( 'kt_ma_db', '1', false );
}, 0 );

/* ---------- Anmeldung ---------- */

/* Angemeldeter Mitarbeiter oder null. Code-Aenderung oder "inaktiv" beendet die Sitzung sofort. */
function kt_ma_user() {
	global $wpdb;
	$tok = preg_replace( '/[^A-Za-z0-9]/', '', (string) ( $_COOKIE['kt_ma'] ?? '' ) );
	if ( strlen( $tok ) < 30 ) {
		return null;
	}
	$s = get_transient( 'kt_ma_s_' . substr( kt_ze_hash( $tok ), 0, 40 ) );
	if ( ! is_array( $s ) ) {
		return null;
	}
	$st = $wpdb->get_row( $wpdb->prepare( 'SELECT * FROM ' . kt_ze_t( 'staff' ) . ' WHERE id=%d AND active=1', (int) $s['id'] ) );
	return ( $st && $st->pin_hash !== '' && hash_equals( $st->pin_hash, $s['pin'] ) && hash_equals( kt_ma_key(), $s['key'] ) ) ? $st : null;
}

function kt_ma_cookie( $val, $expires ) {
	setcookie( 'kt_ma', $val, array( 'expires' => $expires, 'path' => '/' . KT_MA_SLUG . '/', 'secure' => is_ssl(), 'httponly' => true, 'samesite' => 'Strict' ) );
}

/* 5 Fehlversuche = 15 Min. Sperre, hoechstens 15 Fehlversuche je Mitarbeiter und Tag */
function kt_ma_login( $in ) {
	global $wpdb;
	if ( ! kt_ma_key_ok( $in['k'] ?? '' ) ) {
		return array( 'ok' => false, 'err' => 'link' );
	}
	$id   = (int) ( $in['id'] ?? 0 );
	$pin  = (string) ( $in['pin'] ?? '' );
	$ip   = 'kt_ma_ip_' . md5( (string) ( $_SERVER['REMOTE_ADDR'] ?? '' ) );
	$kurz = 'kt_ma_f_' . $id;
	$tag  = 'kt_ma_fd_' . $id . '_' . current_time( 'Ymd' );
	if ( (int) get_transient( $kurz ) >= 5 || (int) get_transient( $tag ) >= 15 || (int) get_transient( $ip ) >= 30 ) {
		return array( 'ok' => false, 'err' => 'locked' );
	}
	$st = $wpdb->get_row( $wpdb->prepare( 'SELECT * FROM ' . kt_ze_t( 'staff' ) . ' WHERE id=%d AND active=1', $id ) );
	if ( ! $st || $st->pin_hash === '' || ! preg_match( '/^\d{4,6}$/', $pin ) || ! hash_equals( $st->pin_hash, kt_ze_hash( 'pin:' . $pin ) ) ) {
		set_transient( $kurz, (int) get_transient( $kurz ) + 1, 900 );
		set_transient( $tag, (int) get_transient( $tag ) + 1, 86400 );
		set_transient( $ip, (int) get_transient( $ip ) + 1, 3600 );
		return array( 'ok' => false, 'err' => 'pin' );
	}
	delete_transient( $kurz );
	$tok = wp_generate_password( 40, false, false );
	set_transient( 'kt_ma_s_' . substr( kt_ze_hash( $tok ), 0, 40 ), array( 'id' => (int) $st->id, 'pin' => $st->pin_hash, 'key' => kt_ma_key() ), KT_MA_DAYS * 86400 );
	kt_ma_cookie( $tok, time() + KT_MA_DAYS * 86400 );
	return array( 'ok' => true, 'name' => $st->name );
}

/* ---------- Putzplan ---------- */

function kt_ma_initials( $name ) {
	$o = '';
	foreach ( preg_split( '/[\s\-]+/u', trim( (string) $name ), -1, PREG_SPLIT_NO_EMPTY ) as $p ) {
		$o .= mb_strtoupper( mb_substr( $p, 0, 1 ) );
	}
	return mb_substr( $o, 0, 3 );
}

/* Woche relativ zu heute (0 = laufende, negativ = frueher) */
function kt_ma_week( $off ) {
	$off    = max( -12, min( 0, (int) $off ) );
	$today  = strtotime( current_time( 'Y-m-d' ) . ' 12:00:00 UTC' );
	$monday = $today - ( (int) gmdate( 'N', $today ) - 1 ) * 86400 + $off * 7 * 86400;
	return array( $off, $monday, gmdate( 'o-W', $monday ) );
}

function kt_ma_putz( $me, $off ) {
	global $wpdb;
	list( $off, $monday, $week ) = kt_ma_week( $off );
	$rows = $wpdb->get_results( $wpdb->prepare( 'SELECT p.task,p.day,p.staff_id,p.ts,s.name FROM ' . kt_ma_table() . ' p LEFT JOIN ' . kt_ze_t( 'staff' ) . ' s ON s.id=p.staff_id WHERE p.week=%s', $week ) );
	$done = array();
	foreach ( (array) $rows as $r ) {
		$done[ $r->task . '_' . (int) $r->day ] = array( 'i' => kt_ma_initials( $r->name ), 'n' => (string) $r->name, 'w' => mysql2date( 'd.m. H:i', $r->ts ), 'own' => (int) $r->staff_id === (int) $me->id );
	}
	$days = array();
	for ( $i = 0; $i < 5; $i++ ) {
		$t      = $monday + $i * 86400;
		$ds     = gmdate( 'Y-m-d', $t );
		$days[] = array( 'd' => gmdate( 'd.m.', $t ), 'today' => $ds === current_time( 'Y-m-d' ), 'future' => $ds > current_time( 'Y-m-d' ), 'holiday' => kt_ze_holidays( (int) gmdate( 'Y', $t ) )[ $ds ] ?? '' );
	}
	return array( 'ok' => true, 'off' => $off, 'kw' => (int) gmdate( 'W', $monday ), 'from' => gmdate( 'd.m.', $monday ), 'to' => gmdate( 'd.m.Y', $monday + 4 * 86400 ), 'days' => $days, 'daily' => kt_ma_daily(), 'friday' => kt_ma_friday(), 'done' => (object) $done );
}

/* Abhaken nur in der laufenden Woche und nicht im Voraus; zuruecknehmen kann man nur eigene Haken */
function kt_ma_tick( $me, $in ) {
	global $wpdb;
	list( , $monday, $week ) = kt_ma_week( 0 );
	$task = (string) ( $in['task'] ?? '' );
	$day  = (int) ( $in['day'] ?? 0 );
	if ( isset( kt_ma_daily()[ $task ] ) ) {
		if ( $day < 1 || $day > 5 || gmdate( 'Y-m-d', $monday + ( $day - 1 ) * 86400 ) > current_time( 'Y-m-d' ) ) {
			return array( 'ok' => false, 'err' => 'tag' );
		}
	} elseif ( isset( kt_ma_friday()[ $task ] ) ) {
		$day = 0;
	} else {
		return array( 'ok' => false, 'err' => 'action' );
	}
	if ( ! empty( $in['on'] ) ) {
		$wpdb->query( $wpdb->prepare( 'INSERT IGNORE INTO ' . kt_ma_table() . ' (week,task,day,staff_id,ts) VALUES (%s,%s,%d,%d,%s)', $week, $task, $day, $me->id, current_time( 'mysql' ) ) );
	} else {
		$wpdb->delete( kt_ma_table(), array( 'week' => $week, 'task' => $task, 'day' => $day, 'staff_id' => (int) $me->id ) );
	}
	return kt_ma_putz( $me, 0 );
}

/* ---------- Arbeitszeit (dieselbe Auswertung wie am Tablet, nur fuer die angemeldete Person) ---------- */

function kt_ma_zeit( $me, $ym ) {
	$tmp = wp_generate_password( 32, false, false );
	set_transient( 'kt_ze_ses_' . $tmp, (int) $me->id, 60 );
	$r = kt_ze_api( array( 'a' => 'overview', 'sess' => $tmp, 'ym' => (string) $ym ) );
	delete_transient( 'kt_ze_ses_' . $tmp );
	if ( ! empty( $r['ok'] ) ) {
		list( $state, $last ) = kt_ze_state( (int) $me->id );
		$r['state'] = $state;
		$r['since'] = ( $last && $state !== 'out' ) ? substr( $last->ts, 11, 5 ) : '';
		$r['today'] = kt_ze_today( (int) $me->id );
	}
	return $r;
}

function kt_ma_api( $in ) {
	$a = (string) ( $in['a'] ?? '' );
	if ( $a === 'login' ) {
		return kt_ma_login( $in );
	}
	$me = kt_ma_user();
	if ( ! $me ) {
		return array( 'ok' => false, 'err' => 'session' );
	}
	if ( $a === 'logout' ) {
		delete_transient( 'kt_ma_s_' . substr( kt_ze_hash( preg_replace( '/[^A-Za-z0-9]/', '', (string) $_COOKIE['kt_ma'] ) ), 0, 40 ) );
		kt_ma_cookie( '', time() - 3600 );
		return array( 'ok' => true );
	}
	if ( $a === 'putz' ) {
		return kt_ma_putz( $me, $in['off'] ?? 0 );
	}
	if ( $a === 'tick' ) {
		return kt_ma_tick( $me, $in );
	}
	if ( $a === 'zeit' ) {
		return kt_ma_zeit( $me, $in['ym'] ?? '' );
	}
	return array( 'ok' => false, 'err' => 'action' );
}

/* ---------- Seite ---------- */

add_action( 'init', function () {
	$path = trim( (string) wp_parse_url( $_SERVER['REQUEST_URI'] ?? '', PHP_URL_PATH ), '/' );
	if ( $path !== KT_MA_SLUG || ! function_exists( 'kt_ze_api' ) ) {
		return;
	}
	$post = ( $_SERVER['REQUEST_METHOD'] ?? '' ) === 'POST';
	$k    = (string) ( $_GET['k'] ?? '' );
	$me   = kt_ma_user();
	// Ohne gueltigen Link und ohne Anmeldung verhaelt sich die Adresse wie jede unbekannte Seite
	if ( ! $post && ! $me && ! kt_ma_key_ok( $k ) ) {
		return;
	}
	if ( ! defined( 'DONOTCACHEPAGE' ) ) {
		define( 'DONOTCACHEPAGE', true );
	}
	nocache_headers();
	header( 'Cache-Control: no-store, no-cache, must-revalidate, max-age=0' );
	header( 'X-Robots-Tag: noindex, nofollow, noarchive' );
	header( 'Referrer-Policy: no-referrer' );
	header( 'X-Frame-Options: DENY' );
	status_header( 200 );
	if ( $post ) {
		header( 'Content-Type: application/json; charset=utf-8' );
		$json = stripos( (string) ( $_SERVER['CONTENT_TYPE'] ?? '' ), 'application/json' ) === 0;
		$in   = $json ? json_decode( (string) file_get_contents( 'php://input' ), true ) : null;
		echo wp_json_encode( is_array( $in ) ? kt_ma_api( $in ) : array( 'ok' => false, 'err' => 'action' ) );
		exit;
	}
	if ( isset( $_GET['manifest'] ) ) {
		header( 'Content-Type: application/manifest+json; charset=utf-8' );
		$icons = array();
		foreach ( array( 192, 512 ) as $s ) {
			$u = get_site_icon_url( $s );
			if ( $u ) {
				$icons[] = array( 'src' => $u, 'sizes' => "{$s}x{$s}", 'type' => 'image/png' );
			}
		}
		echo wp_json_encode( array( 'name' => 'JB Mitarbeiter-Portal', 'short_name' => 'JB Portal', 'start_url' => '/' . KT_MA_SLUG . '/?k=' . kt_ma_key(), 'scope' => '/' . KT_MA_SLUG . '/', 'display' => 'standalone', 'background_color' => '#f5f5f5', 'theme_color' => '#4a4a4a', 'icons' => $icons ) );
		exit;
	}
	global $wpdb;
	$staff = array();
	if ( ! $me ) {
		foreach ( $wpdb->get_results( 'SELECT id,name FROM ' . kt_ze_t( 'staff' ) . " WHERE active=1 AND pin_hash<>'' ORDER BY name" ) as $r ) {
			$staff[] = array( 'id' => (int) $r->id, 'name' => $r->name );
		}
	}
	$key = kt_ma_key_ok( $k ) ? $k : '';
	header( 'Content-Type: text/html; charset=utf-8' );
	echo str_replace(
		array( '__BOOT__', '__MANIFEST__', '__ICON__' ),
		array(
			wp_json_encode( array( 'k' => $key, 'me' => $me ? $me->name : '', 'staff' => $staff ), JSON_HEX_TAG | JSON_HEX_AMP ),
			$key ? '<link rel="manifest" href="?manifest=1&amp;k=' . esc_attr( $key ) . '">' : '',
			esc_url( (string) get_site_icon_url( 180 ) ),
		),
		kt_ma_page()
	);
	exit;
}, 2 );

function kt_ma_page() {
	return <<<'KTHTML'
<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex,nofollow">
<meta name="theme-color" content="#4a4a4a">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="JB Portal">
<link rel="apple-touch-icon" href="__ICON__">
__MANIFEST__
<title>JB Mitarbeiter-Portal</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
[hidden]{display:none!important}
body{font-family:'Source Sans 3','Source Sans Pro','Segoe UI',system-ui,sans-serif;background:#f5f5f5;color:#1c1c1c;font-size:17px;line-height:1.4}
h1,h2,h3,.tile b{font-family:Tahoma,Arial,sans-serif;color:#2b2b2b}
button,select,input{font:inherit}
button{cursor:pointer}
.top{background:#fff;padding:12px 16px;text-align:center}
.top img{height:34px;max-width:80%;object-fit:contain}
.band{background:#4a4a4a;color:#fff;padding:12px 16px;display:flex;align-items:center;gap:12px}
.band h1{color:#fff;font-size:19px;flex:1}
.band button{background:transparent;color:#fff;border:1px solid #8a8a8a;border-radius:6px;padding:6px 12px;font-size:15px}
main{max-width:720px;margin:0 auto;padding:16px 12px 40px}
.card{background:#fff;border:1px solid #d8d8d8;border-radius:10px;padding:16px;margin-bottom:14px}
label{display:block;font-weight:700;margin:10px 0 4px;color:#334155}
select,input{width:100%;padding:12px;border:1px solid #c9ced6;border-radius:8px;background:#fff}
.btn{width:100%;margin-top:16px;background:#334155;color:#fff;border:0;border-radius:8px;padding:13px;font-weight:700}
.err{color:#b23b3b;margin-top:10px}
.tiles{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.tile{background:#fff;border:1px solid #d8d8d8;border-top:4px solid #334155;border-radius:10px;padding:22px 14px;text-align:left}
.tile b{display:block;font-size:18px;margin-bottom:4px}
.tile span{color:#666;font-size:15px}
.nav{display:flex;align-items:center;gap:10px;margin-bottom:12px;text-align:center}
.nav div{flex:1;font-weight:700}
.nav button{border:1px solid #c9ced6;background:#fff;border-radius:8px;padding:7px 15px;color:#334155}
.nav button:disabled{opacity:.3;cursor:default}
h2{font-size:17px;border-left:3px solid #334155;padding-left:10px;margin:18px 0 8px}
.days{display:grid;grid-template-columns:repeat(5,1fr);gap:6px;margin-bottom:12px}
.days button{border:1px solid #c9ced6;background:#fff;border-radius:8px;padding:6px 0;line-height:1.2}
.days button small{display:block;font-size:12px;color:#777}
.days button.on{background:#334155;border-color:#334155;color:#fff}
.days button.on small{color:#c9c9c9}
.days button.today{box-shadow:inset 0 -3px 0 #e5392d}
.task{display:flex;align-items:center;gap:12px;width:100%;text-align:left;background:#fff;border:1px solid #d8d8d8;border-radius:10px;padding:12px;margin-bottom:7px;color:#1c1c1c}
.task i{flex:none;width:28px;height:28px;border:2px solid #334155;border-radius:6px;font-style:normal;font-weight:700;display:flex;align-items:center;justify-content:center}
.task.done{background:#eef6ef;border-color:#cbe3cf}
.task.done i{background:#2f7d4a;border-color:#2f7d4a;color:#fff}
.task span{flex:1}
.task small{color:#555;font-size:13px;text-align:right}
.task:disabled{cursor:default;opacity:.6}
.task.done:disabled{opacity:1}
.hint{color:#666;font-size:15px;margin:0 0 10px}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:12px}
.stats div{background:#fff;border:1px solid #d8d8d8;border-radius:10px;padding:10px;text-align:center}
.stats b{display:block;font-size:21px;font-family:Tahoma,Arial,sans-serif}
.stats span{font-size:13px;color:#666}
.wrap{overflow-x:auto;background:#fff;border:1px solid #d8d8d8;border-radius:10px}
table{width:100%;border-collapse:collapse;font-size:15px;font-variant-numeric:tabular-nums}
th,td{padding:7px 6px;text-align:left;border-bottom:1px solid #e6e6e6;white-space:nowrap}
th{background:#f0efec;font-size:13px}
td.h{white-space:normal;color:#666;font-size:13px}
</style>
</head>
<body>
<div class="top"><img src="https://kaffeetechniker.de/wp-content/uploads/2026/08/jb-logo-kaffeemaschinen-scaled.png" alt="JB Kaffeemaschinen Service &amp; Verkauf"></div>
<div class="band"><button id="back" hidden>&larr; Start</button><h1 id="title">Mitarbeiter-Portal</h1><button id="out" hidden>Abmelden</button></div>
<main id="main"></main>
<script>
(function(){
var B=__BOOT__,view='',day=0,P=null,seq=0;
var M=document.getElementById('main'),T=document.getElementById('title'),BK=document.getElementById('back'),OUT=document.getElementById('out');
var WD=['Mo','Di','Mi','Do','Fr'],ST={working:'Angemeldet',pause:'Pause',out:'Nicht angemeldet'};
function esc(x){return String(x==null?'':x).replace(/[&<>"']/g,function(c){return '&#'+c.charCodeAt(0)+';';});}
function post(o){return fetch(location.pathname,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(o),cache:'no-store',credentials:'same-origin'}).then(function(r){if(!r.ok)throw new Error();return r.json();});}
/* Antworten, die nach einem Ansichtswechsel eintreffen, werden verworfen */
function call(o,cb){var n=++seq;post(o).then(function(r){if(n!==seq)return;if(!r.ok&&r.err==='session'){B.me='';login('Bitte neu anmelden.');return;}cb(r);}).catch(function(){if(n===seq)M.insertAdjacentHTML('afterbegin','<p class="err">Keine Verbindung. Bitte noch einmal versuchen.</p>');});}
function head(title,back){seq++;T.textContent=title;BK.hidden=!back;OUT.hidden=!B.me;window.scrollTo(0,0);}
function login(msg){view='login';head('Mitarbeiter-Portal',false);
 if(!B.k||!B.staff.length){M.innerHTML='<div class="card">'+esc(msg||'')+' Bitte öffne den Portal-Link erneut. Erscheint kein Name, fehlt noch dein Code in der Zeiterfassung.</div>';return;}
 M.innerHTML='<form class="card" id="f"><label for="n">Name</label><select id="n">'+B.staff.map(function(s){return '<option value="'+s.id+'">'+esc(s.name)+'</option>';}).join('')+'</select><label for="p">Dein Code (wie am Zeiterfassungs-Tablet)</label><input id="p" type="password" inputmode="numeric" maxlength="6" autocomplete="off"><button class="btn">Anmelden</button><p class="err" id="e">'+esc(msg||'')+'</p></form>';
 document.getElementById('f').onsubmit=function(ev){ev.preventDefault();
  post({a:'login',k:B.k,id:document.getElementById('n').value,pin:document.getElementById('p').value}).then(function(r){
   if(r.ok){B.me=r.name;start();return;}
   document.getElementById('p').value='';
   document.getElementById('e').textContent=r.err==='locked'?'Zu viele Fehlversuche. Bitte später erneut versuchen.':(r.err==='pin'?'Name oder Code stimmt nicht.':'Dieser Link ist nicht mehr gültig.');
  }).catch(function(){document.getElementById('e').textContent='Keine Verbindung.';});};
}
function start(){view='start';head('Hallo '+B.me.split(' ')[0],false);
 M.innerHTML='<div class="tiles"><button class="tile" id="t1"><b>Putzplan</b><span>Tägliche Aufgaben und Freitagsputz</span></button><button class="tile" id="t2"><b>Arbeitszeit</b><span>Deine Zeiten und Urlaub</span></button></div>';
 document.getElementById('t1').onclick=function(){day=0;putz(0);};
 document.getElementById('t2').onclick=function(){zeit('');};
}
function putz(off){view='putz';head('Putzplan',true);M.innerHTML='<p class="hint">Lade …</p>';call({a:'putz',off:off},drawPutz);}
function item(id,label,d,locked){
 var x=P.done[id+'_'+d],off=locked||(x&&!x.own);
 return '<button class="task'+(x?' done':'')+'" data-t="'+id+'" data-d="'+d+'"'+(off?' disabled':'')+'><i>'+(x?'&#10003;':'')+'</i><span>'+esc(label)+'</span>'+(x?'<small title="'+esc(x.n)+'">'+esc(x.i)+'<br>'+esc(x.w)+'</small>':'')+'</button>';
}
function drawPutz(r){
 if(!r.ok){M.innerHTML='<p class="err">Das ging nicht. Bitte neu laden.</p>';return;}
 P=r;
 if(!day){day=5;r.days.forEach(function(d,i){if(d.today)day=i+1;});}
 var cur=r.off===0,d=r.days[day-1];
 var h='<div class="nav"><button id="pv"'+(r.off<=-12?' disabled':'')+'>&lsaquo;</button><div>KW '+r.kw+' &middot; '+r.from+' &ndash; '+r.to+'</div><button id="nx"'+(cur?' disabled':'')+'>&rsaquo;</button></div>';
 h+='<h2>Täglich</h2><div class="days">'+r.days.map(function(x,i){return '<button data-day="'+(i+1)+'" class="'+(day===i+1?'on ':'')+(x.today?'today':'')+'">'+WD[i]+'<small>'+x.d+'</small></button>';}).join('')+'</div>';
 if(d.holiday)h+='<p class="hint">Feiertag: '+esc(d.holiday)+'</p>';
 if(!cur)h+='<p class="hint">Frühere Woche, nur zum Ansehen.</p>';else if(d.future)h+='<p class="hint">Dieser Tag liegt noch in der Zukunft.</p>';
 Object.keys(r.daily).forEach(function(id){h+=item(id,r.daily[id],day,!cur||d.future);});
 h+='<h2>Jeden Freitag</h2>';
 Object.keys(r.friday).forEach(function(id){h+=item(id,r.friday[id],0,!cur);});
 M.innerHTML=h;
 document.getElementById('pv').onclick=function(){putz(r.off-1);};
 document.getElementById('nx').onclick=function(){day=0;putz(r.off+1);};
 M.querySelectorAll('[data-day]').forEach(function(b){b.onclick=function(){day=+b.getAttribute('data-day');drawPutz(P);};});
 M.querySelectorAll('.task').forEach(function(b){b.onclick=function(){b.disabled=true;var s=window.scrollY;call({a:'tick',task:b.getAttribute('data-t'),day:+b.getAttribute('data-d'),on:b.classList.contains('done')?0:1},function(n){if(!n.ok){putz(0);return;}drawPutz(n);window.scrollTo(0,s);});};});
}
function zeit(ym){view='zeit';head('Arbeitszeit',true);M.innerHTML='<p class="hint">Lade …</p>';call({a:'zeit',ym:ym},function(r){
 if(!r.ok){M.innerHTML='<p class="err">Das ging nicht. Bitte neu laden.</p>';return;}
 var v=r.vac,h='<div class="stats"><div><b>'+esc(r.today.net)+'</b><span>heute</span></div><div><b>'+esc(r.sum)+'</b><span>im Monat</span></div><div><b>'+(v.anspruch-v.genommen)+'</b><span>Resturlaub '+v.jahr+'</span></div></div>';
 h+='<p class="hint">Status: '+ST[r.state]+(r.since?' seit '+esc(r.since)+' Uhr':'')+' &middot; Urlaub: '+v.genommen+' von '+v.anspruch+' Tagen genommen'+(v.angefragt?', '+v.angefragt+' angefragt':'')+'</p>';
 h+='<div class="nav"><button id="pv"'+(r.prev?'':' disabled')+'>&lsaquo;</button><div>'+esc(r.monat)+'</div><button id="nx"'+(r.next?'':' disabled')+'>&rsaquo;</button></div>';
 h+='<div class="wrap"><table><tr><th>Tag</th><th>Kommen</th><th>Gehen</th><th>Pause</th><th>Netto</th><th>Hinweis</th></tr>'+r.rows.map(function(x){return '<tr><td>'+esc(x.d)+'</td><td>'+esc(x.k)+'</td><td>'+esc(x.g)+'</td><td>'+esc(x.p)+'</td><td><b>'+esc(x.n)+'</b></td><td class="h">'+esc(x.h)+'</td></tr>';}).join('')+'</table></div>';
 if(r.leaves.length)h+='<h2>Kommende Abwesenheiten</h2><div class="card">'+r.leaves.map(function(l){return '<div>'+esc(l.from)+' &ndash; '+esc(l.to)+': '+esc(l.kind)+' ('+esc(l.status)+')</div>';}).join('')+'</div>';
 M.innerHTML=h;
 document.getElementById('pv').onclick=function(){zeit(r.prev);};
 document.getElementById('nx').onclick=function(){zeit(r.next);};
});}
BK.onclick=start;
OUT.onclick=function(){post({a:'logout'}).then(function(){location.reload();});};
/* beim Zurueckkehren in die App den Putzplan auffrischen */
document.addEventListener('visibilitychange',function(){if(!document.hidden&&view==='putz'&&P)call({a:'putz',off:P.off},drawPutz);});
if(B.me)start();else login('');
})();
</script>
</body>
</html>
KTHTML;
}

/* ---------- Backend: Link ---------- */

// Link auch per REST abrufbar, nur fuer angemeldete Administratoren
add_action( 'rest_api_init', function () {
	register_rest_route( 'kt-ma/v1', '/link', array(
		'methods'             => 'GET',
		'permission_callback' => function () {
			return current_user_can( 'manage_options' );
		},
		'callback'            => function () {
			global $wpdb;
			return array(
				'url'        => home_url( '/' . KT_MA_SLUG . '/?k=' . kt_ma_key() ),
				'mit_code'   => (int) $wpdb->get_var( 'SELECT COUNT(*) FROM ' . kt_ze_t( 'staff' ) . " WHERE active=1 AND pin_hash<>''" ),
				'aktiv'      => (int) $wpdb->get_var( 'SELECT COUNT(*) FROM ' . kt_ze_t( 'staff' ) . ' WHERE active=1' ),
			);
		},
	) );
} );

add_action( 'admin_menu', function () {
	add_submenu_page( 'kt-ze', 'Mitarbeiter-Portal', 'Mitarbeiter-Portal', 'manage_options', 'kt-ma', function () {
		if ( ! current_user_can( 'manage_options' ) ) {
			return;
		}
		if ( isset( $_POST['kt_ma_new'] ) ) {
			check_admin_referer( 'kt_ma' );
			delete_option( 'kt_ma_key' );
			echo '<div class="notice notice-success"><p>Neuer Link erzeugt. Der alte gilt nicht mehr, alle wurden abgemeldet.</p></div>';
		}
		$url = home_url( '/' . KT_MA_SLUG . '/?k=' . kt_ma_key() );
		echo '<div class="wrap"><h1>Mitarbeiter-Portal</h1><p>Diesen Link nur an Mitarbeiter weitergeben. Am Handy öffnen und „Zum Startbildschirm hinzufügen“.</p>';
		echo '<p><input type="text" readonly class="large-text code" onclick="this.select()" value="' . esc_attr( $url ) . '"></p>';
		echo '<p>Anmeldung mit Name und Code. Codes vergibst du unter <a href="' . esc_url( admin_url( 'admin.php?page=kt-ze&tab=mitarbeiter' ) ) . '">Mitarbeiter &amp; Karten</a>; ohne Code erscheint ein Name nicht im Portal.</p>';
		echo '<form method="post">';
		wp_nonce_field( 'kt_ma' );
		echo '<p><button class="button" name="kt_ma_new" value="1">Neuen Link erzeugen</button></p></form></div>';
	} );
}, 20 );
