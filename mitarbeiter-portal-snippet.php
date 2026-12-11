/* kaffeetechniker.de - Mitarbeiter-Portal (Web-App): Putzplan + eigene Arbeitszeit-Uebersicht.
 * Adresse: /mitarbeiter/?k=<geheimer Schluessel>  (Link im Backend: Zeiterfassung -> Mitarbeiter-Portal).
 * Anmeldung: Name + eigenes Portal-Passwort (der Tablet-Code bleibt davon unberuehrt).
 * Rechte je Person: Putzplan, eigene Zeiten, Zeiten aller verwalten, Zugriffsrechte verwalten.
 * Der Master der Zeiterfassung hat immer alle Rechte; seinen Zugang aendert im Portal nur er selbst.
 * Neue Registrierungen (Name + Passwort) sind erst nach Freischaltung nutzbar (Portal oder Backend).
 * Setzt das Zeiterfassungs-Snippet voraus (Mitarbeiter, Buchungen).
 * Eigene Tabellen: kt_ma_putz, kt_ma_access (Passwort + Rechte), kt_ma_audit (Aenderungen an Zeiten).
 * Einbau: Code Snippets, PHP, "Ueberall ausfuehren" (Deploy: deploy-mitarbeiter-portal.ps1). */
define( 'KT_MA_SLUG', 'mitarbeiter' );
define( 'KT_MA_DAYS', 14 ); // so lange bleibt man angemeldet

function kt_ma_table() {
	global $wpdb;
	return $wpdb->prefix . 'kt_ma_putz';
}

function kt_ma_t( $n ) {
	global $wpdb;
	return $wpdb->prefix . 'kt_ma_' . $n;
}

function kt_ma_rights_list() {
	return array( 'putz' => 'Glanzzeit', 'zeit' => 'Eigene Arbeitszeit sehen', 'verwalten' => 'Arbeitszeiten aller verwalten', 'rechte' => 'Zugriffsrechte verwalten' );
}

function kt_ma_access( $sid ) {
	global $wpdb;
	return $wpdb->get_row( $wpdb->prepare( 'SELECT * FROM ' . kt_ma_t( 'access' ) . ' WHERE staff_id=%d', $sid ) );
}

function kt_ma_rights( $st, $acc ) {
	if ( ! empty( $st->is_master ) ) {
		return array_keys( kt_ma_rights_list() );
	}
	if ( ! $acc ) {
		return array( 'putz', 'zeit' );
	}
	return array_values( array_intersect( explode( ',', (string) $acc->rights ), array_keys( kt_ma_rights_list() ) ) );
}

function kt_ma_staff( $sid ) {
	global $wpdb;
	return $wpdb->get_row( $wpdb->prepare( 'SELECT * FROM ' . kt_ze_t( 'staff' ) . ' WHERE id=%d AND active=1', $sid ) );
}

function kt_ma_daily() {
	return array( 'd1' => 'Vorführgeräte pflegen', 'd2' => 'Geräte sauber halten', 'd3' => 'Wassertank voll?', 'd4' => 'Bohnen voll?', 'd5' => 'Trester leer?', 'd6' => 'Saugen (bei Bedarf)' );
}

/* Wochenputz-Aufgaben; mit $monday kommt alle 2 Wochen das Entkalkerbad dazu (gezaehlt ab KW 50/2026) */
function kt_ma_friday( $monday ) {
	$t = array( 'f1' => 'Geräte abstauben', 'f2' => 'Oberflächen abstauben', 'f3' => 'Saugen und nass wischen', 'f6' => 'Toilette reinigen', 'f4' => 'Mülleimer und Gelben Sack leeren', 'f5' => 'Putzlappen ausschütteln und einpacken' );
	if ( (int) round( ( $monday - strtotime( '2026-12-07 12:00:00 UTC' ) ) / 604800 ) % 2 === 0 ) {
		$t['z1'] = 'Entkalkerbad neu ansetzen (alle 2 Wochen)';
	}
	return $t;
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
	if ( get_option( 'kt_ma_db' ) === '2' ) {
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
	dbDelta( 'CREATE TABLE ' . kt_ma_t( 'access' ) . " (
  staff_id bigint(20) unsigned NOT NULL,
  pass varchar(255) NOT NULL DEFAULT '',
  rights varchar(100) NOT NULL DEFAULT '',
  PRIMARY KEY  (staff_id)
) " . $wpdb->get_charset_collate() . ';' );
	dbDelta( 'CREATE TABLE ' . kt_ma_t( 'audit' ) . " (
  id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  staff_id bigint(20) unsigned NOT NULL,
  day date NOT NULL,
  by_id bigint(20) unsigned NOT NULL,
  ts datetime NOT NULL,
  old_v text NOT NULL,
  new_v text NOT NULL,
  PRIMARY KEY  (id),
  KEY staff_day (staff_id,day)
) " . $wpdb->get_charset_collate() . ';' );
	update_option( 'kt_ma_db', '2', false );
}, 0 );

/* ---------- Anmeldung ---------- */

/* Angemeldeter Mitarbeiter (mit ->rights) oder null. Neues Passwort oder "inaktiv" beendet die Sitzung sofort. */
function kt_ma_user() {
	$tok = preg_replace( '/[^A-Za-z0-9]/', '', (string) ( $_COOKIE['kt_ma'] ?? '' ) );
	if ( strlen( $tok ) < 30 ) {
		return null;
	}
	$s = get_transient( kt_ma_skey( $tok ) );
	if ( ! is_array( $s ) || ! isset( $s['pass'] ) ) {
		return null;
	}
	$st  = kt_ma_staff( (int) $s['id'] );
	$acc = $st ? kt_ma_access( (int) $st->id ) : null;
	if ( ! $acc || $acc->pass === '' || ! hash_equals( $acc->pass, $s['pass'] ) || ! hash_equals( kt_ma_key(), $s['key'] ) ) {
		return null;
	}
	$st->rights = kt_ma_rights( $st, $acc );
	return $st;
}

function kt_ma_skey( $tok ) {
	return 'kt_ma_s_' . substr( kt_ze_hash( $tok ), 0, 40 );
}

function kt_ma_session( $sid, $passhash ) {
	$tok = wp_generate_password( 40, false, false );
	set_transient( kt_ma_skey( $tok ), array( 'id' => (int) $sid, 'pass' => $passhash, 'key' => kt_ma_key() ), KT_MA_DAYS * 86400 );
	kt_ma_cookie( $tok, time() + KT_MA_DAYS * 86400 );
}

function kt_ma_cookie( $val, $expires ) {
	setcookie( 'kt_ma', $val, array( 'expires' => $expires, 'path' => '/' . KT_MA_SLUG . '/', 'secure' => is_ssl(), 'httponly' => true, 'samesite' => 'Strict' ) );
}

/* 5 Fehlversuche = 15 Min. Sperre, hoechstens 15 Fehlversuche je Mitarbeiter und Tag */
function kt_ma_locked( $id ) {
	return (int) get_transient( 'kt_ma_f_' . $id ) >= 5 || (int) get_transient( 'kt_ma_fd_' . $id . '_' . current_time( 'Ymd' ) ) >= 15;
}

function kt_ma_fail( $id ) {
	$kurz = 'kt_ma_f_' . $id;
	$tag  = 'kt_ma_fd_' . $id . '_' . current_time( 'Ymd' );
	set_transient( $kurz, (int) get_transient( $kurz ) + 1, 900 );
	set_transient( $tag, (int) get_transient( $tag ) + 1, 86400 );
}

function kt_ma_login( $in ) {
	if ( ! kt_ma_key_ok( $in['k'] ?? '' ) ) {
		return array( 'ok' => false, 'err' => 'link' );
	}
	$id = (int) ( $in['id'] ?? 0 );
	$ip = 'kt_ma_ip_' . md5( (string) ( $_SERVER['REMOTE_ADDR'] ?? '' ) );
	if ( kt_ma_locked( $id ) || (int) get_transient( $ip ) >= 30 ) {
		return array( 'ok' => false, 'err' => 'locked' );
	}
	$st  = kt_ma_staff( $id );
	$acc = $st ? kt_ma_access( $id ) : null;
	if ( ! $acc || $acc->pass === '' || ! password_verify( (string) ( $in['pass'] ?? '' ), $acc->pass ) ) {
		kt_ma_fail( $id );
		set_transient( $ip, (int) get_transient( $ip ) + 1, 3600 );
		return array( 'ok' => false, 'err' => 'pass' );
	}
	delete_transient( 'kt_ma_f_' . $id );
	kt_ma_session( $id, $acc->pass );
	return array( 'ok' => true, 'name' => $st->name, 'rights' => kt_ma_rights( $st, $acc ) );
}

/* ---------- Passwoerter und Rechte ---------- */

/* Rechte (null = unveraendert) und Passwort ('' = unveraendert) speichern. Rueckgabe: '' oder Fehlertext. */
function kt_ma_save_access( $sid, $rights, $pass ) {
	global $wpdb;
	$st = kt_ma_staff( $sid );
	if ( ! $st ) {
		return 'Mitarbeiter nicht gefunden.';
	}
	if ( $pass !== '' && ( mb_strlen( $pass ) < 8 || strlen( $pass ) > 72 ) ) {
		return 'Das Passwort braucht mindestens 8 Zeichen (höchstens 72).';
	}
	$acc  = kt_ma_access( $sid );
	$r    = $rights === null ? kt_ma_rights( $st, $acc ) : array_values( array_intersect( (array) $rights, array_keys( kt_ma_rights_list() ) ) );
	$hash = $pass !== '' ? password_hash( $pass, PASSWORD_DEFAULT ) : ( $acc ? $acc->pass : '' );
	$wpdb->replace( kt_ma_t( 'access' ), array( 'staff_id' => (int) $sid, 'pass' => $hash, 'rights' => implode( ',', $r ) ) );
	if ( $pass !== '' ) {
		delete_transient( 'kt_ma_f_' . $sid );
		delete_transient( 'kt_ma_fd_' . $sid . '_' . current_time( 'Ymd' ) );
	}
	return '';
}

function kt_ma_access_list( $me ) {
	global $wpdb;
	$out = array();
	foreach ( $wpdb->get_results( 'SELECT * FROM ' . kt_ze_t( 'staff' ) . ' WHERE active=1 ORDER BY name' ) as $s ) {
		$acc   = kt_ma_access( (int) $s->id );
		$out[] = array( 'id' => (int) $s->id, 'name' => $s->name, 'master' => (bool) $s->is_master, 'pass' => $acc && $acc->pass !== '', 'rights' => kt_ma_rights( $s, $acc ), 'locked' => (bool) $s->is_master && ! $me->is_master );
	}
	return array( 'ok' => true, 'staff' => $out, 'list' => kt_ma_rights_list() );
}

function kt_ma_access_set( $me, $in ) {
	$sid = (int) ( $in['id'] ?? 0 );
	$st  = kt_ma_staff( $sid );
	// Den Zugang eines Masters darf nur ein Master aendern, sonst koennte man ihn uebernehmen
	if ( ! $st || ( $st->is_master && ! $me->is_master ) ) {
		return array( 'ok' => false, 'msg' => 'Dafür fehlt dir das Recht.' );
	}
	$pass = (string) ( $in['pass'] ?? '' );
	$err  = kt_ma_save_access( $sid, (array) ( $in['rights'] ?? array() ), $pass );
	if ( $err ) {
		return array( 'ok' => false, 'msg' => $err );
	}
	if ( $pass !== '' && $sid === (int) $me->id ) {
		kt_ma_session( $sid, kt_ma_access( $sid )->pass );
	}
	return array( 'ok' => true );
}

function kt_ma_own_pass( $me, $in ) {
	$sid = (int) $me->id;
	if ( kt_ma_locked( $sid ) ) {
		return array( 'ok' => false, 'msg' => 'Zu viele Fehlversuche. Bitte später erneut versuchen.' );
	}
	if ( ! password_verify( (string) ( $in['old'] ?? '' ), kt_ma_access( $sid )->pass ) ) {
		kt_ma_fail( $sid );
		return array( 'ok' => false, 'msg' => 'Das bisherige Passwort stimmt nicht.' );
	}
	$new = (string) ( $in['new'] ?? '' );
	$err = $new === '' ? 'Bitte ein neues Passwort eingeben.' : kt_ma_save_access( $sid, null, $new );
	if ( $err ) {
		return array( 'ok' => false, 'msg' => $err );
	}
	kt_ma_session( $sid, kt_ma_access( $sid )->pass );
	return array( 'ok' => true );
}

/* ---------- Neue Registrierung (wird erst durch Freischalten nutzbar) ---------- */

function kt_ma_regs() {
	$r = get_option( 'kt_ma_reg', array() );
	return is_array( $r ) ? $r : array();
}

function kt_ma_register( $in ) {
	if ( ! kt_ma_key_ok( $in['k'] ?? '' ) ) {
		return array( 'ok' => false, 'msg' => 'Dieser Link ist nicht mehr gültig.' );
	}
	$name = mb_substr( trim( sanitize_text_field( (string) ( $in['name'] ?? '' ) ) ), 0, 80 );
	$pass = (string) ( $in['pass'] ?? '' );
	if ( mb_strlen( $name ) < 3 ) {
		return array( 'ok' => false, 'msg' => 'Bitte Vor- und Nachnamen eingeben.' );
	}
	if ( mb_strlen( $pass ) < 8 || strlen( $pass ) > 72 ) {
		return array( 'ok' => false, 'msg' => 'Das Passwort braucht mindestens 8 Zeichen (höchstens 72).' );
	}
	$ip   = 'kt_ma_rg_' . md5( (string) ( $_SERVER['REMOTE_ADDR'] ?? '' ) );
	$regs = kt_ma_regs();
	if ( (int) get_transient( $ip ) >= 5 || count( $regs ) >= 10 ) {
		return array( 'ok' => false, 'msg' => 'Gerade sind keine weiteren Registrierungen möglich.' );
	}
	set_transient( $ip, (int) get_transient( $ip ) + 1, 86400 );
	$regs[ wp_generate_password( 12, false, false ) ] = array( 'name' => $name, 'pass' => password_hash( $pass, PASSWORD_DEFAULT ), 'ts' => current_time( 'mysql' ) );
	update_option( 'kt_ma_reg', $regs, false );
	wp_mail( KT_ZE_MAIL_TO, 'Mitarbeiter-Portal: neue Registrierung', $name . " hat sich im Mitarbeiter-Portal registriert und wartet auf Freischaltung.\n\nFreischalten: " . admin_url( 'admin.php?page=kt-ma' ) );
	return array( 'ok' => true );
}

/* Offene Registrierungen samt moeglicher Zuordnung; $master = darf auch einem Master zuordnen */
function kt_ma_reg_list( $master ) {
	global $wpdb;
	$targets = array();
	foreach ( $wpdb->get_results( 'SELECT * FROM ' . kt_ze_t( 'staff' ) . ' WHERE active=1 ORDER BY name' ) as $st ) {
		if ( $st->is_master && ! $master ) {
			continue;
		}
		$acc       = kt_ma_access( (int) $st->id );
		$targets[] = array( 'id' => (int) $st->id, 'name' => $st->name, 'pass' => $acc && $acc->pass !== '' );
	}
	$out = array();
	foreach ( kt_ma_regs() as $rid => $r ) {
		$match = 0;
		foreach ( $targets as $t ) {
			if ( mb_strtolower( $t['name'] ) === mb_strtolower( $r['name'] ) ) {
				$match = $t['id'];
			}
		}
		$out[] = array( 'rid' => (string) $rid, 'name' => $r['name'], 'when' => mysql2date( 'd.m.Y H:i', $r['ts'] ), 'match' => $match );
	}
	return array( 'regs' => $out, 'targets' => $targets );
}

/* Freischalten ($target = Mitarbeiter-ID oder "new") oder ablehnen. Rueckgabe: '' oder Fehlertext. */
function kt_ma_reg_decide( $rid, $target, $approve, $master ) {
	global $wpdb;
	$regs = kt_ma_regs();
	if ( ! isset( $regs[ $rid ] ) ) {
		return 'Diese Registrierung gibt es nicht mehr.';
	}
	if ( $approve ) {
		if ( $target === 'new' ) {
			$wpdb->insert( kt_ze_t( 'staff' ), array( 'name' => $regs[ $rid ]['name'], 'uid' => '', 'email' => '', 'vac_days' => 30, 'active' => 1, 'is_master' => 0, 'created' => current_time( 'mysql' ) ) );
			$st = kt_ma_staff( (int) $wpdb->insert_id );
		} else {
			$st = kt_ma_staff( (int) $target );
		}
		if ( ! $st || ( $st->is_master && ! $master ) ) {
			return 'Bitte auswählen, zu wem die Registrierung gehört.';
		}
		$acc = kt_ma_access( (int) $st->id );
		$wpdb->replace( kt_ma_t( 'access' ), array( 'staff_id' => (int) $st->id, 'pass' => $regs[ $rid ]['pass'], 'rights' => implode( ',', kt_ma_rights( $st, $acc ) ) ) );
	}
	unset( $regs[ $rid ] );
	update_option( 'kt_ma_reg', $regs, false );
	return '';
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

/* Tag des Wochenputzes (1 = Mo ... 5 = Fr): Freitag, bei Feiertag der letzte Arbeitstag davor */
function kt_ma_wday( $monday ) {
	for ( $i = 4; $i >= 0; $i-- ) {
		$t = $monday + $i * 86400;
		if ( ! isset( kt_ze_holidays( (int) gmdate( 'Y', $t ) )[ gmdate( 'Y-m-d', $t ) ] ) ) {
			return $i + 1;
		}
	}
	return 0;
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
	return array( 'ok' => true, 'off' => $off, 'kw' => (int) gmdate( 'W', $monday ), 'from' => gmdate( 'd.m.', $monday ), 'to' => gmdate( 'd.m.Y', $monday + 4 * 86400 ), 'days' => $days, 'wtag' => kt_ma_wday( $monday ), 'daily' => kt_ma_daily(), 'friday' => kt_ma_friday( $monday ), 'done' => (object) $done );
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
	} elseif ( isset( kt_ma_friday( $monday )[ $task ] ) ) {
		$w = kt_ma_wday( $monday );
		if ( ! $w || gmdate( 'Y-m-d', $monday + ( $w - 1 ) * 86400 ) > current_time( 'Y-m-d' ) ) {
			return array( 'ok' => false, 'err' => 'tag' );
		}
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

/* ---------- Zeiten verwalten (Recht "verwalten") ---------- */

function kt_ma_ym( $ym ) {
	$cur   = current_time( 'Y-m' );
	$lower = gmdate( 'Y-m', strtotime( $cur . '-01 12:00:00 UTC -24 months' ) );
	$ym    = preg_match( '/^\d{4}-\d{2}$/', (string) $ym ) ? (string) $ym : $cur;
	return array( max( $lower, min( $cur, $ym ) ), $lower, $cur );
}

function kt_ma_nav( $ym, $lower, $cur ) {
	return array(
		'ym'    => $ym,
		'monat' => mysql2date( 'F Y', $ym . '-01' ),
		'prev'  => $ym > $lower ? gmdate( 'Y-m', strtotime( $ym . '-01 12:00:00 UTC -1 month' ) ) : null,
		'next'  => $ym < $cur ? gmdate( 'Y-m', strtotime( $ym . '-01 12:00:00 UTC +1 month' ) ) : null,
	);
}

/* Monat einer Person, laufender Tag inklusive der noch offenen Zeit */
function kt_ma_month( $sid, $ym ) {
	list( $rows ) = kt_ze_month_rows( $sid, $ym );
	$today = current_time( 'Y-m-d' );
	$td    = kt_ze_today( $sid );
	list( $state ) = kt_ze_state( $sid );
	$sum  = 0;
	$open = 0;
	$out  = array();
	foreach ( $rows as $r ) {
		$net   = $r['net'];
		$pause = $r['pause'];
		$secs  = $r['netsec'];
		$note  = $r['note'] ?: ( $r['missing'] ? 'keine Buchung' : '' );
		if ( $r['date'] === $today && $td['any'] ) {
			$net   = $td['net'];
			$pause = $td['pause'];
			$secs  = $td['net_s'];
			$note  = $state !== 'out' ? 'läuft' : $note;
		}
		$sum  += $secs;
		$open += strpos( $r['note'], 'Gehen fehlt' ) !== false ? 1 : 0;
		$out[] = array( 'date' => $r['date'], 'd' => $r['label'], 'k' => $r['in'], 'g' => $r['out'], 'p' => $pause, 'n' => $net, 'h' => $note );
	}
	return array( 'rows' => $out, 'sum' => kt_ze_hm( $sum ), 'open' => $open );
}

function kt_ma_team( $ym ) {
	global $wpdb;
	list( $ym, $lower, $cur ) = kt_ma_ym( $ym );
	$y   = (int) substr( $ym, 0, 4 );
	$out = array();
	foreach ( $wpdb->get_results( 'SELECT * FROM ' . kt_ze_t( 'staff' ) . ' WHERE active=1 ORDER BY name' ) as $s ) {
		$sid = (int) $s->id;
		$m   = kt_ma_month( $sid, $ym );
		list( $state, $last ) = kt_ze_state( $sid );
		$out[] = array( 'id' => $sid, 'name' => $s->name, 'state' => $state, 'since' => ( $last && $state !== 'out' ) ? substr( $last->ts, 11, 5 ) : '', 'today' => kt_ze_today( $sid )['net'], 'sum' => $m['sum'], 'open' => $m['open'], 'rest' => (float) $s->vac_days - kt_ze_vac_taken( $sid, $y ) );
	}
	return array( 'ok' => true, 'staff' => $out ) + kt_ma_nav( $ym, $lower, $cur );
}

function kt_ma_person( $sid, $ym ) {
	list( $ym, $lower, $cur ) = kt_ma_ym( $ym );
	$st = kt_ma_staff( $sid );
	if ( ! $st ) {
		return array( 'ok' => false );
	}
	$m = kt_ma_month( $sid, $ym );
	return array( 'ok' => true, 'id' => (int) $sid, 'name' => $st->name, 'rows' => $m['rows'], 'sum' => $m['sum'], 'today' => current_time( 'Y-m-d' ), 'first' => $lower . '-01' ) + kt_ma_nav( $ym, $lower, $cur );
}

function kt_ma_date_ok( $d ) {
	list( , $lower ) = kt_ma_ym( '' );
	return preg_match( '/^(\d{4})-(\d{2})-(\d{2})$/', $d, $m ) && checkdate( (int) $m[2], (int) $m[3], (int) $m[1] ) && $d >= $lower . '-01' && $d <= current_time( 'Y-m-d' );
}

function kt_ma_logs( $sid, $date ) {
	global $wpdb;
	return (array) $wpdb->get_results( $wpdb->prepare( 'SELECT id,type,ts FROM ' . kt_ze_t( 'log' ) . ' WHERE staff_id=%d AND ts BETWEEN %s AND %s ORDER BY ts,id', $sid, "$date 00:00:00", "$date 23:59:59" ) );
}

function kt_ma_text( $logs ) {
	$o = array();
	foreach ( $logs as $l ) {
		$o[] = ( kt_ze_types()[ $l->type ] ?? $l->type ) . ' ' . substr( $l->ts, 11, 5 );
	}
	return $o ? implode( ', ', $o ) : 'keine Buchung';
}

function kt_ma_day( $sid, $date ) {
	global $wpdb;
	$st = kt_ma_staff( $sid );
	if ( ! $st || ! kt_ma_date_ok( $date ) ) {
		return array( 'ok' => false, 'msg' => 'Dieser Tag kann nicht bearbeitet werden.' );
	}
	$logs = kt_ma_logs( $sid, $date );
	$rows = array();
	foreach ( $logs as $l ) {
		$rows[] = array( 'id' => (int) $l->id, 't' => $l->type, 'z' => substr( $l->ts, 11, 5 ) );
	}
	$hist = array();
	foreach ( (array) $wpdb->get_results( $wpdb->prepare( 'SELECT a.ts,a.old_v,a.new_v,s.name FROM ' . kt_ma_t( 'audit' ) . ' a LEFT JOIN ' . kt_ze_t( 'staff' ) . ' s ON s.id=a.by_id WHERE a.staff_id=%d AND a.day=%s ORDER BY a.id DESC LIMIT 5', $sid, $date ) ) as $a ) {
		$hist[] = array( 'w' => mysql2date( 'd.m.Y H:i', $a->ts ), 'n' => (string) $a->name, 'old' => $a->old_v, 'new' => $a->new_v );
	}
	return array( 'ok' => true, 'id' => (int) $sid, 'name' => $st->name, 'date' => $date, 'label' => mysql2date( 'd.m.Y', $date ), 'rows' => $rows, 'stand' => md5( kt_ma_text( $logs ) ), 'types' => kt_ze_types(), 'hist' => $hist );
}

/* Ersetzt die Buchungen eines Tages. Unveraenderte bleiben unberuehrt, jede Aenderung wird protokolliert. */
function kt_ma_day_save( $me, $in ) {
	global $wpdb;
	$sid  = (int) ( $in['id'] ?? 0 );
	$date = (string) ( $in['date'] ?? '' );
	if ( ! kt_ma_staff( $sid ) || ! kt_ma_date_ok( $date ) ) {
		return array( 'ok' => false, 'msg' => 'Dieser Tag kann nicht bearbeitet werden.' );
	}
	$logs = kt_ma_logs( $sid, $date );
	if ( ! hash_equals( md5( kt_ma_text( $logs ) ), (string) ( $in['stand'] ?? '' ) ) ) {
		return array( 'ok' => false, 'msg' => 'Die Buchungen wurden inzwischen geändert. Bitte den Tag neu öffnen.' );
	}
	$old = array();
	foreach ( $logs as $l ) {
		$old[ (int) $l->id ] = $l;
	}
	$new = array();
	foreach ( array_slice( array_values( (array) ( $in['rows'] ?? array() ) ), 0, 20 ) as $i => $r ) {
		$t = (string) ( $r['t'] ?? '' );
		$z = (string) ( $r['z'] ?? '' );
		if ( ! isset( kt_ze_types()[ $t ] ) || ! preg_match( '/^([01]\d|2[0-3]):[0-5]\d$/', $z ) ) {
			return array( 'ok' => false, 'msg' => 'Bitte bei jeder Buchung eine Uhrzeit eingeben.' );
		}
		if ( "$date $z" > current_time( 'Y-m-d H:i' ) ) {
			return array( 'ok' => false, 'msg' => 'Zeiten in der Zukunft sind nicht möglich.' );
		}
		$new[] = array( 'id' => (int) ( $r['id'] ?? 0 ), 't' => $t, 'z' => $z, 'i' => $i );
	}
	usort( $new, function ( $a, $b ) {
		return strcmp( $a['z'], $b['z'] ) ?: $a['i'] - $b['i'];
	} );
	$state = 'out';
	foreach ( $new as $r ) {
		if ( ! in_array( $r['t'], kt_ze_allowed( $state ), true ) ) {
			return array( 'ok' => false, 'msg' => 'Die Reihenfolge passt nicht bei „' . kt_ze_types()[ $r['t'] ] . ' ' . $r['z'] . '“ (Kommen, Pause, Pause beendet, Gehen).' );
		}
		$state = array( 'kommen' => 'working', 'pause_start' => 'pause', 'pause_ende' => 'working', 'gehen' => 'out' )[ $r['t'] ];
	}
	$before = kt_ma_text( $logs );
	$keep   = array();
	foreach ( $new as $r ) {
		$o = $old[ $r['id'] ] ?? null;
		if ( $o && ! isset( $keep[ $r['id'] ] ) ) {
			$keep[ $r['id'] ] = true;
			if ( $o->type !== $r['t'] || substr( $o->ts, 11, 5 ) !== $r['z'] ) {
				$wpdb->update( kt_ze_t( 'log' ), array( 'type' => $r['t'], 'ts' => "$date {$r['z']}:00", 'edited' => 1 ), array( 'id' => $r['id'] ) );
			}
		} else {
			$wpdb->insert( kt_ze_t( 'log' ), array( 'staff_id' => $sid, 'type' => $r['t'], 'ts' => "$date {$r['z']}:00", 'edited' => 1, 'via_pin' => 0 ) );
		}
	}
	foreach ( array_keys( $old ) as $id ) {
		if ( ! isset( $keep[ $id ] ) ) {
			$wpdb->delete( kt_ze_t( 'log' ), array( 'id' => $id ) );
		}
	}
	$after = kt_ma_text( kt_ma_logs( $sid, $date ) );
	if ( $after !== $before ) {
		$wpdb->insert( kt_ma_t( 'audit' ), array( 'staff_id' => $sid, 'day' => $date, 'by_id' => (int) $me->id, 'ts' => current_time( 'mysql' ), 'old_v' => $before, 'new_v' => $after ) );
	}
	return array( 'ok' => true );
}

function kt_ma_api( $in ) {
	$a = (string) ( $in['a'] ?? '' );
	if ( $a === 'login' ) {
		return kt_ma_login( $in );
	}
	if ( $a === 'register' ) {
		return kt_ma_register( $in );
	}
	$me = kt_ma_user();
	if ( ! $me ) {
		return array( 'ok' => false, 'err' => 'session' );
	}
	if ( $a === 'logout' ) {
		delete_transient( kt_ma_skey( preg_replace( '/[^A-Za-z0-9]/', '', (string) $_COOKIE['kt_ma'] ) ) );
		kt_ma_cookie( '', time() - 3600 );
		return array( 'ok' => true );
	}
	if ( $a === 'passwort' ) {
		return kt_ma_own_pass( $me, $in );
	}
	// Jede weitere Aktion verlangt das passende Recht
	$need = array( 'putz' => 'putz', 'tick' => 'putz', 'zeit' => 'zeit', 'team' => 'verwalten', 'person' => 'verwalten', 'day' => 'verwalten', 'daysave' => 'verwalten', 'access' => 'rechte', 'accessset' => 'rechte', 'regset' => 'rechte' );
	if ( ! isset( $need[ $a ] ) ) {
		return array( 'ok' => false, 'err' => 'action' );
	}
	if ( ! in_array( $need[ $a ], $me->rights, true ) ) {
		return array( 'ok' => false, 'err' => 'recht', 'msg' => 'Dafür fehlt dir das Recht.' );
	}
	switch ( $a ) {
		case 'putz':
			return kt_ma_putz( $me, $in['off'] ?? 0 );
		case 'tick':
			return kt_ma_tick( $me, $in );
		case 'zeit':
			return kt_ma_zeit( $me, $in['ym'] ?? '' );
		case 'team':
			return kt_ma_team( $in['ym'] ?? '' );
		case 'person':
			return kt_ma_person( (int) ( $in['id'] ?? 0 ), $in['ym'] ?? '' );
		case 'day':
			return kt_ma_day( (int) ( $in['id'] ?? 0 ), (string) ( $in['date'] ?? '' ) );
		case 'daysave':
			return kt_ma_day_save( $me, $in );
		case 'access':
			return kt_ma_access_list( $me ) + kt_ma_reg_list( (bool) $me->is_master );
		case 'regset':
			$err = kt_ma_reg_decide( (string) ( $in['rid'] ?? '' ), (string) ( $in['target'] ?? '' ), ! empty( $in['approve'] ), (bool) $me->is_master );
			return array( 'ok' => $err === '', 'msg' => $err );
		default:
			return kt_ma_access_set( $me, $in );
	}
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
		foreach ( $wpdb->get_results( 'SELECT s.id,s.name FROM ' . kt_ze_t( 'staff' ) . ' s JOIN ' . kt_ma_t( 'access' ) . " a ON a.staff_id=s.id WHERE s.active=1 AND a.pass<>'' ORDER BY s.name" ) as $r ) {
			$staff[] = array( 'id' => (int) $r->id, 'name' => $r->name );
		}
	}
	$key = kt_ma_key_ok( $k ) ? $k : '';
	header( 'Content-Type: text/html; charset=utf-8' );
	echo str_replace(
		array( '__BOOT__', '__MANIFEST__', '__ICON__' ),
		array(
			wp_json_encode( array( 'k' => $key, 'me' => $me ? $me->name : '', 'rights' => $me ? $me->rights : array(), 'staff' => $staff ), JSON_HEX_TAG | JSON_HEX_AMP ),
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
.tiles{display:grid;grid-template-columns:1fr;gap:10px}
.tile{background:#fff;border:1px solid #d8d8d8;border-top:4px solid #334155;border-radius:10px;padding:18px 16px;text-align:left}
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
.row{display:block;width:100%;text-align:left;background:#fff;border:1px solid #d8d8d8;border-radius:10px;padding:13px 14px;margin-bottom:8px;color:#1c1c1c}
.row b{font-family:Tahoma,Arial,sans-serif;display:block}
.row span{display:block;font-size:15px;color:#555}
.row em{display:block;font-style:normal;font-size:14px;color:#b23b3b}
tr.click{cursor:pointer}
tr.click td:first-child{color:#334155;text-decoration:underline}
.line{display:flex;gap:8px;margin-bottom:8px}
.line select{flex:1;min-width:0}
.line input[type=time]{width:120px}
.line input[type=date]{flex:1}
.line button{border:1px solid #c9ced6;background:#fff;border-radius:8px;padding:0 14px;color:#334155}
.sec{width:100%;margin-top:8px;background:#fff;color:#334155;border:1px solid #334155;border-radius:8px;padding:11px}
.check{display:flex;align-items:center;gap:10px;font-weight:400;color:#1c1c1c;margin:8px 0}
.check input{width:20px;height:20px;flex:none}
.ok{color:#2f7d4a;margin-top:10px}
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
function head(title,back){seq++;T.textContent=title;BK.hidden=!back;BK.textContent='← '+(typeof back==='function'?'Zurück':'Start');BK.onclick=typeof back==='function'?back:start;OUT.hidden=!B.me;window.scrollTo(0,0);}
function login(msg){view='login';head('Mitarbeiter-Portal',false);
 if(!B.k){M.innerHTML='<div class="card">'+esc(msg||'')+' Bitte öffne den Portal-Link erneut.</div>';return;}
 var neu='<button type="button" class="sec" id="reg">Neu registrieren</button>';
 if(!B.staff.length){M.innerHTML='<div class="card">'+esc(msg||'')+' Noch ist niemand freigeschaltet.'+neu+'</div>';document.getElementById('reg').onclick=register;return;}
 M.innerHTML='<form class="card" id="f"><label for="n">Name</label><select id="n">'+B.staff.map(function(s){return '<option value="'+s.id+'">'+esc(s.name)+'</option>';}).join('')+'</select><label for="p">Passwort</label><input id="p" type="password" maxlength="72" autocomplete="current-password"><button class="btn">Anmelden</button>'+neu+'<p class="err" id="e">'+esc(msg||'')+'</p></form>';
 document.getElementById('reg').onclick=register;
 document.getElementById('f').onsubmit=function(ev){ev.preventDefault();
  post({a:'login',k:B.k,id:document.getElementById('n').value,pass:document.getElementById('p').value}).then(function(r){
   if(r.ok){B.me=r.name;B.rights=r.rights;start();return;}
   document.getElementById('p').value='';
   document.getElementById('e').textContent=r.err==='locked'?'Zu viele Fehlversuche. Bitte später erneut versuchen.':(r.err==='pass'?'Name oder Passwort stimmt nicht.':'Dieser Link ist nicht mehr gültig.');
  }).catch(function(){document.getElementById('e').textContent='Keine Verbindung.';});};
}
function register(){view='reg';head('Neu registrieren',function(){login('');});
 M.innerHTML='<form class="card" id="f"><label>Vor- und Nachname</label><input id="rn" maxlength="80" autocomplete="name"><label>Passwort (mindestens 8 Zeichen)</label><input id="r1" type="password" maxlength="72" autocomplete="new-password"><label>Passwort wiederholen</label><input id="r2" type="password" maxlength="72" autocomplete="new-password"><button class="btn">Registrieren</button><p class="err" id="e"></p></form>';
 document.getElementById('f').onsubmit=function(ev){ev.preventDefault();var e=document.getElementById('e'),p=document.getElementById('r1').value;
  if(p!==document.getElementById('r2').value){e.textContent='Die beiden Passwörter sind verschieden.';return;}
  post({a:'register',k:B.k,name:document.getElementById('rn').value,pass:p}).then(function(r){
   if(!r.ok){e.textContent=r.msg;return;}
   M.innerHTML='<div class="card"><b>Danke, deine Registrierung ist angekommen.</b><p class="hint">Du kannst dich anmelden, sobald sie freigeschaltet wurde.</p></div>';
  }).catch(function(){e.textContent='Keine Verbindung.';});};
}
function start(){view='start';head('Hallo '+B.me.split(' ')[0],false);
 var tiles=[['putz','Glanzzeit','Was heute im Laden zu tun ist',function(){day=0;putz(0);}],
  ['zeit','Meine Arbeitszeit','Deine Zeiten und Urlaub',function(){zeit('');}],
  ['verwalten','Arbeitszeiten verwalten','Alle Mitarbeiter, nachtragen und ändern',function(){team('');}],
  ['rechte','Zugriffsrechte','Passwörter und Rechte vergeben',access]].filter(function(t){return B.rights.indexOf(t[0])>=0;});
 M.innerHTML='<div class="tiles">'+tiles.map(function(t,i){return '<button class="tile" data-i="'+i+'"><b>'+t[1]+'</b><span>'+t[2]+'</span></button>';}).join('')+'</div><button class="sec" id="pw">Mein Passwort ändern</button>';
 M.querySelectorAll('.tile').forEach(function(b){b.onclick=tiles[+b.getAttribute('data-i')][3];});
 $('pw').onclick=password;
}
function $(id){return document.getElementById(id);}
function fail(r){M.innerHTML='<p class="err">'+esc(r.msg||'Das ging nicht. Bitte neu laden.')+'</p>';}
function loading(){M.innerHTML='<p class="hint">Lade …</p>';}
function monthNav(r){return '<div class="nav"><button id="pv"'+(r.prev?'':' disabled')+'>&lsaquo;</button><div>'+esc(r.monat)+'</div><button id="nx"'+(r.next?'':' disabled')+'>&rsaquo;</button></div>';}
function bindNav(r,fn){$('pv').onclick=function(){fn(r.prev);};$('nx').onclick=function(){fn(r.next);};}
function table(rows,upTo){return '<div class="wrap"><table><tr><th>Tag</th><th>Kommen</th><th>Gehen</th><th>Pause</th><th>Netto</th><th>Hinweis</th></tr>'+rows.map(function(x){return '<tr'+(upTo&&x.date<=upTo?' class="click" data-date="'+x.date+'"':'')+'><td>'+esc(x.d)+'</td><td>'+esc(x.k)+'</td><td>'+esc(x.g)+'</td><td>'+esc(x.p)+'</td><td><b>'+esc(x.n)+'</b></td><td class="h">'+esc(x.h)+'</td></tr>';}).join('')+'</table></div>';}
function team(ym){view='team';head('Arbeitszeiten',true);loading();call({a:'team',ym:ym},function(r){
 if(!r.ok){fail(r);return;}
 M.innerHTML=monthNav(r)+r.staff.map(function(s){return '<button class="row" data-id="'+s.id+'"><b>'+esc(s.name)+'</b><span>'+ST[s.state]+(s.since?' seit '+esc(s.since)+' Uhr':'')+' &middot; heute '+esc(s.today)+'</span><span>Monat '+esc(s.sum)+' Std. &middot; Resturlaub '+s.rest+' Tage</span>'+(s.open?'<em>'+s.open+' Tag(e) ohne „Gehen“</em>':'')+'</button>';}).join('');
 bindNav(r,team);
 M.querySelectorAll('.row').forEach(function(b){b.onclick=function(){person(+b.getAttribute('data-id'),r.ym);};});
});}
function person(id,ym){view='person';head('Arbeitszeiten',function(){team(ym);});loading();call({a:'person',id:id,ym:ym},function(r){
 if(!r.ok){fail(r);return;}
 T.textContent=r.name;
 M.innerHTML=monthNav(r)+'<p class="hint">Monatssumme: <b>'+esc(r.sum)+'</b> Std. Zum Ändern oder Nachtragen den Tag antippen.</p>'+table(r.rows,r.today)+'<h2>Anderen Tag nachtragen</h2><div class="line"><input type="date" id="nd" min="'+r.first+'" max="'+r.today+'" value="'+r.today+'"><button id="go">Öffnen</button></div>';
 bindNav(r,function(m){person(id,m);});
 M.querySelectorAll('tr.click').forEach(function(t){t.onclick=function(){dayEdit(id,t.getAttribute('data-date'));};});
 $('go').onclick=function(){if($('nd').value)dayEdit(id,$('nd').value);};
});}
function dayEdit(id,date){var back=function(){person(id,date.slice(0,7));};view='day';head('Tag bearbeiten',back);loading();call({a:'day',id:id,date:date},function(r){
 if(!r.ok){fail(r);return;}
 T.textContent=r.name;
 var empty=!r.rows.length,rows=r.rows.map(function(x){return {id:x.id,t:x.t,z:x.z};});
 if(empty)rows=['kommen','pause_start','pause_ende','gehen'].map(function(t){return {id:0,t:t,z:''};});
 M.innerHTML='<div class="card"><h2 style="margin-top:0">'+esc(r.label)+'</h2><div id="ls"></div><button class="sec" id="add">+ Buchung</button><button class="btn" id="sv">Speichern</button><p class="err" id="e"></p></div>'+(r.hist.length?'<h2>Änderungen</h2><div class="card">'+r.hist.map(function(h){return '<p class="hint">'+esc(h.w)+' von '+esc(h.n)+'<br>vorher: '+esc(h.old)+'<br>nachher: '+esc(h['new'])+'</p>';}).join('')+'</div>':'');
 function draw(){$('ls').innerHTML=rows.map(function(x,i){return '<div class="line" data-i="'+i+'"><select>'+Object.keys(r.types).map(function(k){return '<option value="'+k+'"'+(k===x.t?' selected':'')+'>'+esc(r.types[k])+'</option>';}).join('')+'</select><input type="time" value="'+x.z+'"><button type="button" aria-label="Entfernen">&times;</button></div>';}).join('')||'<p class="hint">Keine Buchungen. Beim Speichern wird der Tag geleert.</p>';
  $('ls').querySelectorAll('.line').forEach(function(l){var x=rows[+l.getAttribute('data-i')];
   l.querySelector('select').onchange=function(){x.t=this.value;};
   l.querySelector('input').oninput=function(){x.z=this.value;};
   l.querySelector('button').onclick=function(){rows.splice(rows.indexOf(x),1);draw();};});}
 draw();
 $('add').onclick=function(){rows.push({id:0,t:rows.length&&rows[rows.length-1].t!=='gehen'?'gehen':'kommen',z:''});draw();};
 $('sv').onclick=function(){
  /* beim Nachtragen eines leeren Tages werden nicht ausgefuellte Zeilen ausgelassen */
  var send=empty?rows.filter(function(x){return x.z;}):rows;
  if(empty&&!send.length){$('e').textContent='Bitte mindestens eine Uhrzeit eingeben.';return;}
  if(!send.length&&!confirm('Alle Buchungen dieses Tages löschen?'))return;
  $('sv').disabled=true;
  call({a:'daysave',id:id,date:date,stand:r.stand,rows:send},function(n){
   if(n.ok){back();return;}
   $('sv').disabled=false;$('e').textContent=n.msg||'Das ging nicht.';});};
});}
function access(){view='access';head('Zugriffsrechte',true);loading();call({a:'access'},function(r){
 if(!r.ok){fail(r);return;}
 var rg=r.regs.map(function(g){return '<div class="card" data-rid="'+esc(g.rid)+'"><h2 style="margin-top:0">Neu: '+esc(g.name)+'</h2><p class="hint">registriert am '+esc(g.when)+'</p><label>Gehört zu</label><select><option value="">Bitte wählen</option>'+r.targets.map(function(t){return '<option value="'+t.id+'"'+(t.id===g.match?' selected':'')+'>'+esc(t.name)+(t.pass?' (Passwort wird ersetzt)':'')+'</option>';}).join('')+'<option value="new">Neuer Mitarbeiter</option></select><button class="btn" data-ok="1">Freischalten</button><button class="sec" data-ok="0">Ablehnen</button><p class="err"></p></div>';}).join('');
 M.innerHTML=rg+'<p class="hint">Wer noch kein Passwort hat, kann sich nicht anmelden. Passwort mindestens 8 Zeichen.</p>'+r.staff.map(function(s){
  var off=s.locked?' disabled':'';
  return '<form class="card" data-id="'+s.id+'"><h2 style="margin-top:0">'+esc(s.name)+'</h2>'+Object.keys(r.list).map(function(k){return '<label class="check"><input type="checkbox" value="'+k+'"'+(s.rights.indexOf(k)>=0?' checked':'')+(s.master||s.locked?' disabled':'')+'>'+esc(r.list[k])+'</label>';}).join('')+(s.master?'<p class="hint">Master: hat immer alle Rechte.</p>':'')+'<label>'+(s.pass?'Neues Passwort (leer = unverändert)':'Passwort vergeben (noch keins)')+'</label><input type="password" maxlength="72" autocomplete="new-password"'+off+'><button class="btn"'+off+'>Speichern</button><p></p></form>';}).join('');
 M.querySelectorAll('[data-ok]').forEach(function(b){b.onclick=function(){var c=b.parentNode;
  call({a:'regset',rid:c.getAttribute('data-rid'),target:c.querySelector('select').value,approve:+b.getAttribute('data-ok')},function(n){if(n.ok){access();return;}c.querySelector('p.err').textContent=n.msg||'Das ging nicht.';});};});
 M.querySelectorAll('form').forEach(function(f){f.onsubmit=function(ev){ev.preventDefault();
  var id=+f.getAttribute('data-id'),pw=f.querySelector('input[type=password]'),m=f.querySelector('p:last-child');
  post({a:'accessset',id:id,pass:pw.value,rights:[].map.call(f.querySelectorAll('input[type=checkbox]:checked'),function(c){return c.value;})}).then(function(n){
   m.className=n.ok?'ok':'err';m.textContent=n.ok?'Gespeichert.':(n.msg||'Das ging nicht. Bitte neu anmelden.');if(n.ok)pw.value='';
  }).catch(function(){m.className='err';m.textContent='Keine Verbindung.';});};});
});}
function password(){view='pw';head('Passwort ändern',true);
 M.innerHTML='<form class="card" id="f"><label>Bisheriges Passwort</label><input type="password" id="o" autocomplete="current-password"><label>Neues Passwort (mindestens 8 Zeichen)</label><input type="password" id="n1" maxlength="72" autocomplete="new-password"><label>Neues Passwort wiederholen</label><input type="password" id="n2" maxlength="72" autocomplete="new-password"><button class="btn">Speichern</button><p id="e"></p></form>';
 $('f').onsubmit=function(ev){ev.preventDefault();var e=$('e');e.className='err';
  if($('n1').value!==$('n2').value){e.textContent='Die beiden neuen Passwörter sind verschieden.';return;}
  call({a:'passwort',old:$('o').value,'new':$('n1').value},function(n){e.className=n.ok?'ok':'err';e.textContent=n.ok?'Passwort geändert.':n.msg;if(n.ok)$('f').reset();});};
}
function putz(off){view='putz';head('Glanzzeit',true);M.innerHTML='<p class="hint">Lade …</p>';call({a:'putz',off:off},drawPutz);}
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
 h+='<div class="days">'+r.days.map(function(x,i){return '<button data-day="'+(i+1)+'" class="'+(day===i+1?'on ':'')+(x.today?'today':'')+'">'+WD[i]+'<small>'+x.d+'</small></button>';}).join('')+'</div>';
 if(d.holiday){h+='<p class="hint">Feiertag: '+esc(d.holiday)+'. Heute ist nichts zu tun.</p>';}
 else{
  var big=day===r.wtag,locked=!cur||d.future;
  if(!cur)h+='<p class="hint">Frühere Woche, nur zum Ansehen.</p>';else if(d.future)h+='<p class="hint">Dieser Tag liegt noch in der Zukunft.</p>';
  h+='<h2>Jeden Tag</h2>';
  /* am Wochenputz-Tag entfaellt "Saugen (bei Bedarf)", weil ohnehin gesaugt wird */
  Object.keys(r.daily).forEach(function(id){if(!(big&&id==='d6'))h+=item(id,r.daily[id],day,locked);});
  if(big){h+='<h2>'+(day===5?'Freitagsputz':'Wochenputz (Freitag ist Feiertag)')+'</h2>';
   Object.keys(r.friday).forEach(function(id){h+=item(id,r.friday[id],0,locked);});}
 }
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
 h+=table(r.rows);
 if(r.leaves.length)h+='<h2>Kommende Abwesenheiten</h2><div class="card">'+r.leaves.map(function(l){return '<div>'+esc(l.from)+' &ndash; '+esc(l.to)+': '+esc(l.kind)+' ('+esc(l.status)+')</div>';}).join('')+'</div>';
 M.innerHTML=h;
 document.getElementById('pv').onclick=function(){zeit(r.prev);};
 document.getElementById('nx').onclick=function(){zeit(r.next);};
});}
OUT.onclick=function(){post({a:'logout'}).then(function(){location.reload();});};
/* beim Zurueckkehren in die App die Glanzzeit auffrischen */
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
				'mit_passwort' => (int) $wpdb->get_var( 'SELECT COUNT(*) FROM ' . kt_ze_t( 'staff' ) . ' s JOIN ' . kt_ma_t( 'access' ) . " a ON a.staff_id=s.id WHERE s.active=1 AND a.pass<>''" ),
				'aktiv'      => (int) $wpdb->get_var( 'SELECT COUNT(*) FROM ' . kt_ze_t( 'staff' ) . ' WHERE active=1' ),
			);
		},
	) );
} );

add_action( 'admin_menu', function () {
	add_submenu_page( 'kt-ze', 'Mitarbeiter-Portal', 'Mitarbeiter-Portal', 'manage_options', 'kt-ma', 'kt_ma_admin_page' );
}, 20 );

function kt_ma_admin_page() {
	global $wpdb;
	if ( ! current_user_can( 'manage_options' ) ) {
		return;
	}
	if ( isset( $_POST['kt_ma_new'] ) ) {
		check_admin_referer( 'kt_ma' );
		delete_option( 'kt_ma_key' );
		echo '<div class="notice notice-success"><p>Neuer Link erzeugt. Der alte gilt nicht mehr, alle wurden abgemeldet.</p></div>';
	}
	if ( isset( $_POST['kt_ma_reg'] ) ) {
		check_admin_referer( 'kt_ma' );
		$err = kt_ma_reg_decide( (string) wp_unslash( $_POST['rid'] ?? '' ), sanitize_key( $_POST['target'] ?? '' ), (bool) (int) $_POST['kt_ma_reg'], true );
		echo '<div class="notice notice-' . ( $err ? 'error' : 'success' ) . '"><p>' . esc_html( $err ?: 'Erledigt.' ) . '</p></div>';
	}
	if ( isset( $_POST['kt_ma_save'] ) ) {
		check_admin_referer( 'kt_ma' );
		$err = kt_ma_save_access( (int) $_POST['kt_ma_save'], array_map( 'sanitize_key', (array) ( $_POST['rights'] ?? array() ) ), (string) wp_unslash( $_POST['pass'] ?? '' ) );
		echo '<div class="notice notice-' . ( $err ? 'error' : 'success' ) . '"><p>' . esc_html( $err ?: 'Gespeichert.' ) . '</p></div>';
	}
	echo '<div class="wrap"><h1>Mitarbeiter-Portal</h1><p>Diesen Link nur an Mitarbeiter weitergeben. Am Handy öffnen und „Zum Startbildschirm hinzufügen“.</p>';
	echo '<p><input type="text" readonly class="large-text code" onclick="this.select()" value="' . esc_attr( home_url( '/' . KT_MA_SLUG . '/?k=' . kt_ma_key() ) ) . '"></p>';
	$rl = kt_ma_reg_list( true );
	if ( $rl['regs'] ) {
		echo '<h2>Neue Registrierungen</h2><table class="widefat striped"><tbody>';
		foreach ( $rl['regs'] as $g ) {
			echo '<tr><td><strong>' . esc_html( $g['name'] ) . '</strong><br>' . esc_html( $g['when'] ) . '</td><td><form method="post">';
			wp_nonce_field( 'kt_ma' );
			echo '<input type="hidden" name="rid" value="' . esc_attr( $g['rid'] ) . '">Gehört zu <select name="target"><option value="">Bitte wählen</option>';
			foreach ( $rl['targets'] as $t ) {
				echo '<option value="' . (int) $t['id'] . '"' . ( $t['id'] === $g['match'] ? ' selected' : '' ) . '>' . esc_html( $t['name'] . ( $t['pass'] ? ' (Passwort wird ersetzt)' : '' ) ) . '</option>';
			}
			echo '<option value="new">Neuer Mitarbeiter</option></select> <button class="button button-primary" name="kt_ma_reg" value="1">Freischalten</button> <button class="button" name="kt_ma_reg" value="0">Ablehnen</button></form></td></tr>';
		}
		echo '</tbody></table>';
	}
	echo '<h2>Passwörter und Rechte</h2><p>Ohne Passwort kann sich niemand anmelden. Mindestens 8 Zeichen.</p><table class="widefat striped"><thead><tr><th>Name</th><th>Rechte</th><th>Passwort</th></tr></thead><tbody>';
	foreach ( $wpdb->get_results( 'SELECT * FROM ' . kt_ze_t( 'staff' ) . ' WHERE active=1 ORDER BY name' ) as $s ) {
		$acc  = kt_ma_access( (int) $s->id );
		$have = kt_ma_rights( $s, $acc );
		$form = 'kt-ma-' . (int) $s->id;
		echo '<tr><td><strong>' . esc_html( $s->name ) . '</strong>' . ( $s->is_master ? '<br>Master (alle Rechte)' : '' ) . '</td><td>';
		foreach ( kt_ma_rights_list() as $k => $label ) {
			echo '<label style="display:block"><input type="checkbox" form="' . $form . '" name="rights[]" value="' . esc_attr( $k ) . '"' . ( in_array( $k, $have, true ) ? ' checked' : '' ) . ( $s->is_master ? ' disabled' : '' ) . '> ' . esc_html( $label ) . '</label>';
		}
		echo '</td><td><form method="post" id="' . $form . '">';
		wp_nonce_field( 'kt_ma' );
		echo '<input type="password" name="pass" autocomplete="new-password" maxlength="72" placeholder="' . ( $acc && $acc->pass !== '' ? 'unverändert' : 'noch keins' ) . '"> <button class="button button-primary" name="kt_ma_save" value="' . (int) $s->id . '">Speichern</button></form></td></tr>';
	}
	echo '</tbody></table><form method="post" style="margin-top:24px">';
	wp_nonce_field( 'kt_ma' );
	echo '<p><button class="button" name="kt_ma_new" value="1">Neuen Link erzeugen</button></p></form></div>';
}
