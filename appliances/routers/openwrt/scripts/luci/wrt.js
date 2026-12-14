'use strict';
'require view';
'require fs';
'require ui';

// WireGuard Routing (Services > WireGuard Routing): which tunnel this router's LAN goes
// out through, the kill switch, and the box's ethernet port. Installed by bin/wrt-ctl; its
// ACL lets it run only /usr/local/sbin/wrt and owrt-port (the box's port, tunnel-puck's page
// moves it the same way). The tunnels come from wrt-ctl sync.

var WRT = '/usr/local/sbin/wrt',
    PORT = '/usr/local/sbin/owrt-port';

function readStatus() {
	return fs.exec(WRT, [ 'status' ]).then(function(r) {
		var s = { tunnels: [], stats: {}, paths: {}, splits: {}, pucknet: [] };
		(r.stdout || '').trim().split('\n').forEach(function(line) {
			var f = line.split(' ');
			if (f[0] == 'STATS')
				s.stats[f[1]] = { rx: f[2], tx: f[3], uptime: f[4], addr: f[5] };
			else if (f[0] == 'SPLIT')
				s.splits[f[1]] = f.slice(2).join(' ');
			else if (f[0] == 'PATH')
				s.paths[f[1]] = f.slice(2).join(' ').replace(/ -> /g, ' \u2192 ');
			else if (f[0] == 'PUCKNET' && f.length == 6)
				s.pucknet.push({ addr: f[1], age: f[2], ep: f[3], name: f[4], via: f[5] });
			else if (f[0] == 'TUNNEL')
				s.tunnels.push({ name: f[1], up: f[2], age: f[3], active: f[4] == 'active', desc: f.slice(5).join(' ').replace(/^wrt: /, '') });
			else if (line.indexOf('=') > 0)
				s[line.substr(0, line.indexOf('='))] = line.substr(line.indexOf('=') + 1);
		});
		return s;
	});
}

// size() and ago(): kept in step by hand with the CLI's (wgt/ctl/applctl.py size, ago;
// the table: status_text in wgt/wrt/status.py), which is the source of truth.
function size(n) {
	n = +n;
	if (isNaN(n)) return '?';
	if (n < 1024) return n + ' B';
	if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
	if (n < 1073741824) return (n / 1048576).toFixed(1) + ' MB';
	return (n / 1073741824).toFixed(2) + ' GB';
}

function since(sec) {
	if (sec == '-' || sec === undefined) return '';
	var n = +sec;
	if (n < 120) return n + 's';
	if (n < 7200) return Math.floor(n / 60) + 'm';
	if (n < 172800) return Math.floor(n / 3600) + 'h';
	return Math.floor(n / 86400) + 'd';
}

// The stats column, as LuCI's interface view gives them: received, sent, up for, address.
function statsCell(st) {
	if (!st || (st.uptime == '-' && +st.rx == 0 && +st.tx == 0)) return '';     // down, and nothing yet
	var parts = [ _('received') + ' ' + size(st.rx), _('sent') + ' ' + size(st.tx) ];
	if (since(st.uptime)) parts.push(_('up') + ' ' + since(st.uptime));
	if (st.addr != '-') parts.push(st.addr);
	return parts.join(', ');
}

function ago(age) {
	if (age == 'none') return _('never');
	var n = +age;
	if (n < 120) return n + 's ' + _('ago');
	if (n < 7200) return Math.floor(n / 60) + 'm ' + _('ago');
	return Math.floor(n / 3600) + 'h ' + _('ago');
}

// The uplink as status says it (wgt/ctl/applctl.py uplink_words, the source of truth; the
// other OpenWrt page's is kept in step by hand): which kind, then the device.
function uplinkWords(s) {
	if (!s.UPLINK) return _('none');
	if (/^(phy[0-9]+-sta[0-9]+|wlan[0-9]+|wlp)/.test(s.UPLINK)) return _('Wi-Fi (%s)').format(s.UPLINK);
	if (/^(eth|en)/.test(s.UPLINK) || s.PORT == 'wan' || s.PORT == 'wanport') return _('the ethernet port (%s)').format(s.UPLINK);
	return s.UPLINK;
}

// The one port set as an uplink (owrt-port's PRIORITY; applctl.py PORT_AS_UPLINK): set as
// one isn't in use, which uplinkWords says.
function portRole(s) {
	return s.PRIORITY == 'high' ? _('a WAN uplink, ahead of Wi-Fi (priority high)')
		: s.PRIORITY ? _('a WAN uplink, behind Wi-Fi (priority low): used when Wi-Fi isn\'t connected') : _('the uplink');
}

// pucknet: which boxes this one is linked with, and which way (PUCKNET_SLOT=, then a
// PUCKNET line per box heard from: the pucknet helper's status). Kept in step by hand with
// the other OpenWrt page's (wrt.js, tunnel-puck.js) and the CLI's, the source of truth
// (wgt/ctl/pucknet.py, status_words).
function pucknetWho(p) {
	return p.name != '-' ? p.name + ' (' + p.addr + ')' : _('a box at %s').format(p.addr);
}

function pucknetWords(s) {
	if (!s.PUCKNET_SLOT) return '';
	var links = s.pucknet.map(function(p) {
		var at = p.ep != '-' ? p.ep.replace(/:[0-9]+$/, '') : '';
		return pucknetWho(p) + (p.via == '-'
			? _(', cabled into this one') + (at ? ' (' + at + ')' : '')
			: _(', the box this one is cabled into') + ' (' + p.via + (at ? ', ' + at : '') + ')')
			+ ', ' + _('handshake') + ' ' + ago(p.age);
	});
	var slot = /^[0-9]+$/.test(s.PUCKNET_SLOT) ? _('slot') + ' ' + s.PUCKNET_SLOT + ' (10.102.0.' + s.PUCKNET_SLOT + ')'
		: _('slot') + ' ' + s.PUCKNET_SLOT;
	return slot + ': ' + (links.length ? links.join('; ') : _('no box linked now'));
}

// The Wi-Fi uplink as Travelmate reports it (TRM_SSID, TRM_STATE: openwrt-lib.sh's
// owrt_wifi_state). Kept in step by hand with the other OpenWrt page's (wrt.js,
// tunnel-puck.js) and wrt-ctl status (wgt/wrt/status.py).
function wifiUplink(s) {
	if (!s.TRM_STATE) return _('no status from Travelmate');
	return s.TRM_SSID ? '%s (%s)'.format(s.TRM_SSID, s.TRM_STATE) : s.TRM_STATE;
}

return view.extend({
	load: readStatus,

	// What wrt said; a failure stays on the page (danger, no reload) so it can be read.
	run: function(args, wait, cmd) {
		return fs.exec(cmd || WRT, args).then(function(r) {
			var said = ((r.stderr || '') + (r.stdout || '')).trim();
			if (r.code !== 0) {
				ui.addNotification(null, E('p', said || _('wrt %s failed (exit %d)').format(args.join(' '), r.code)), 'danger');
				return;
			}
			if (said) ui.addNotification(null, E('p', said), 'info');
			return new Promise(function(done) { setTimeout(done, wait || 1500); }).then(function() { location.reload(); });
		}).catch(function(e) {
			ui.addNotification(null, E('p', e.message), 'danger');
		});
	},

	render: function(s) {
		var self = this, on = s.KILLSWITCH == 'on', set = (s.KILLSWITCH_SET || s.KILLSWITCH) == 'on';
		// A status line: label, what it is now, and the button that changes it, right-aligned
		// (as tunnel-puck.js's row: keep the two in step).
		function row(label, value, actions) {
			return E('tr', { 'class': 'tr' }, [
				E('td', { 'class': 'td left', 'width': '25%' }, label),
				E('td', { 'class': 'td left' }, value),
				E('td', { 'class': 'td', 'style': 'text-align:right;width:1%;white-space:nowrap' }, actions || '')
			]);
		}
		// The ethernet port, as tunnel-puck.js shows and moves it (keep the two in step).
		var uplink = s.PORT == 'wan', wanport = s.PORT == 'wanport', wanlan = s.PORT == 'wanlan';
		var portRow = !s.PORT ? '' : row(wanport || wanlan ? _('Ethernet ports') : _('Ethernet port'),
			wanport ? _('one LAN port, and the wan port (%s) for a wired uplink').format(s.WANPORT)
				: wanlan ? _('both LAN (the wan port, %s, too): the uplink is Wi-Fi only').format(s.WANPORT)
				: uplink ? portRole(s) : _('the router\'s LAN'),
			(wanport || wanlan) ? E('button', {
				'class': 'btn cbi-button',
				'click': function() {
					if (wanport && !confirm(_('The wan port (%s) becomes a second LAN port, and the uplink is Wi-Fi only. Continue?').format(s.WANPORT)))
						return;
					return self.run([ wanport ? 'lan' : 'wan' ], 6000, PORT);
				}
			}, wanport ? _('Make it a LAN port') : _('Back to the uplink')) : E('button', {
				'class': 'btn cbi-button',
				'click': function() {
					if (!uplink && !confirm(_('The ethernet port becomes the uplink. If this browser reaches the router through that cable, the page goes away: reach the router through its Wi-Fi afterwards. Continue?')))
						return;
					return self.run([ uplink ? 'lan' : 'wan' ], 6000, PORT);
				}
			}, uplink ? _('Back to the LAN') : _('Make it the uplink')));

		var rows = s.tunnels.map(function(t) {
			return E('tr', { 'class': 'tr' }, [
				E('td', { 'class': 'td' }, t.active ? E('strong', t.name) : t.name),
				// What it carries: a split one only its networks (the rest straight out, the
				// kill switch held off while it's in use), a full one everything.
				E('td', { 'class': 'td', 'title': t.desc }, [
					s.paths[t.name] || t.desc, E('br'),
					E('small', s.splits[t.name]
						? _('Split: only %s through it; the rest straight out (kill switch held off while in use)').format(s.splits[t.name])
						: _('Full: all traffic through it'))
				]),
				E('td', { 'class': 'td' }, t.up),
				E('td', { 'class': 'td' }, ago(t.age)),
				E('td', { 'class': 'td' }, statsCell(s.stats[t.name])),
				// One action, by whether it's up: Stop (use none: none up after, and the choice
				// forgotten), else Start (it comes up, the one in use goes down: one at a time).
				// Not by the choice: after System > Startup's Stop (wrt down) the chosen one is
				// down, and Start brings it back.
				E('td', { 'class': 'td', 'style': 'text-align:right;white-space:nowrap' }, t.up == 'up' ? E('button', {
					'class': 'btn cbi-button cbi-button-reset',
					'click': function() { return self.run([ 'use', 'none' ]); }
				}, _('Stop')) : E('button', {
					'class': 'btn cbi-button cbi-button-apply',
					'click': function() { return self.run([ 'use', t.name ], 5000); }
				}, _('Start')))
			]);
		});
		if (!rows.length)
			rows = [ E('tr', { 'class': 'tr' }, [ E('td', { 'class': 'td', 'colspan': 6 }, _('No tunnels yet: wrt-ctl <router> add <server> on your computer makes one')) ]) ];

		return E('div', { 'class': 'cbi-map' }, [
			E('h2', _('WireGuard Routing')),
			E('div', { 'class': 'cbi-map-descr' }, _('Which WireGuard tunnel this router\'s LAN goes out through, one at a time, and the kill switch: with it on, all traffic is required through WireGuard (no tunnel up: no internet). Switch tunnels here, not under Network > Interfaces, so the router keeps track of the one in use. The tunnels come from wrt-ctl on your computer.')),
			E('div', { 'class': 'cbi-section' }, [
				E('table', { 'class': 'table' }, [
					// Not used while held (a split tunnel in use, or no tunnels): no button, as
					// it would do nothing; a full tunnel's Start turns it on. Otherwise on/off.
					row(_('Kill switch'), s.KILLSWITCH_HELD == 'split'
						? _('not used with a split tunnel: only its networks go through it, the rest straight out. Starting a full tunnel turns it on.')
						: s.KILLSWITCH_HELD == 'none' ? _('not used: no tunnels yet')
						: on && s.tunnels.length && !s.tunnels.some(function(t) { return t.up == 'up'; })
							? E('strong', _('on, and no tunnel up: the LAN has no internet until one starts (or the kill switch is turned off)'))
						: on ? _('on: all traffic required through WireGuard')
						: set ? _('off for now: set to on, but held off while there are no tunnels (it comes on with the first)')
						: _('off: traffic is not required through WireGuard'),
						s.KILLSWITCH_HELD == 'split' || s.KILLSWITCH_HELD == 'none' ? '' : E('button', {
							'class': 'btn cbi-button ' + (set ? 'cbi-button-reset' : 'cbi-button-apply'),
							'click': function() { return self.run([ 'killswitch', set ? 'off' : 'on' ]); }
						}, set ? _('Turn off') : _('Turn on'))),
					portRow,
					row(_('Uplink now'), uplinkWords(s)),
					s.TRM_STATE !== undefined ? row(_('Wi-Fi uplink'), wifiUplink(s)) : '',
					s.PUCKNET_SLOT ? row(_('pucknet'), pucknetWords(s)) : ''
				])
			]),
			E('div', { 'class': 'cbi-section' }, [
				E('h3', _('Tunnels')),
				E('table', { 'class': 'table' }, [
					E('tr', { 'class': 'tr table-titles' }, [
						E('th', { 'class': 'th' }, _('Tunnel')), E('th', { 'class': 'th' }, _('Path')),
						E('th', { 'class': 'th' }, _('State')), E('th', { 'class': 'th' }, _('Last handshake')), E('th', { 'class': 'th' }, _('Traffic')), E('th', { 'class': 'th' }, '')
					])
				].concat(rows))
			])
		]);
	},

	handleSave: null,
	handleSaveApply: null,
	handleReset: null
});
