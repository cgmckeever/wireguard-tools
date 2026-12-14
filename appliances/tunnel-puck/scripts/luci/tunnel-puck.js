'use strict';
'require view';
'require fs';
'require ui';

// tunnel-puck's page in LuCI (Services > Tunnel Puck): its state, on and off (all of it, or
// one gateway's link or clients), at boot or not, and the ethernet port's role. Installed by
// bin/tpk-ctl; it runs only what its ACL allows: tunnel-puck-status, /etc/init.d/tunnel-puck,
// tunnel-puck-gateway (one gateway) and owrt-port (the box's port).

var STATUS = '/usr/local/sbin/tunnel-puck-status',
    SERVICE = '/etc/init.d/tunnel-puck',
    GATEWAY = '/usr/local/sbin/tunnel-puck-gateway',
    PORT = '/usr/local/sbin/owrt-port',
    EXIT = '/usr/local/sbin/tunnel-puck-exit';

function readStatus() {
	return fs.exec(STATUS).then(function(r) {
		var s = { links: [], stats: {}, roles: {}, off: {}, pucknet: [] };
		(r.stdout || '').trim().split('\n').forEach(function(line) {
			var f = line.split(' ');
			if (f[0] == 'STATS')
				s.stats[f[1]] = { rx: f[2], tx: f[3], uptime: f[4], addr: f[5] };
			else if (f[0] == 'ROLE')
				s.roles[f[1]] = { mode: f[2], map: f[3], net: f[4] };
			else if (f[0] == 'GATEWAY')
				s.off[f[1]] = f[2];          // on, link (its link off) or clients (its jumps off)
			else if (f[0] == 'PUCKNET' && f.length == 6)
				s.pucknet.push({ addr: f[1], age: f[2], ep: f[3], name: f[4], via: f[5] });
			else if (f[0] == 'LINK')
				s.links.push({ name: f[1], up: f[2], age: f[3], kind: f[4], peer: f.slice(5).join(' ') });
			else if (line.indexOf('=') > 0)
				s[line.substr(0, line.indexOf('='))] = line.substr(line.indexOf('=') + 1);
		});
		return s;
	});
}

// size() and ago(): kept in step by hand with the CLI's (wgt/ctl/applctl.py size, ago;
// the table: wgt/tpk/status.py), which is the source of truth.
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
function statsCell(st, noAddr) {         // noAddr: a jump's, its own address only plumbing
	if (!st || (st.uptime == '-' && +st.rx == 0 && +st.tx == 0)) return '';     // down, and nothing yet
	var parts = [ _('received') + ' ' + size(st.rx), _('sent') + ' ' + size(st.tx) ];
	if (since(st.uptime)) parts.push(_('up') + ' ' + since(st.uptime));
	if (st.addr != '-' && !noAddr) parts.push(st.addr);
	return parts.join(', ');
}

function ago(age) {
	if (age == 'none') return _('never');
	var n = +age;
	if (n < 120) return n + 's ' + _('ago');
	if (n < 7200) return Math.floor(n / 60) + 'm ' + _('ago');
	return Math.floor(n / 3600) + 'h ' + _('ago');
}

// What a jump is for, from its ROLE line (the mode its PostUp gives tunnel-puck-exit): a
// name, and in plain words what the gateway's devices reach through it. The name follows
// the mode (tpk-ctl mode moves wgpke_/wgpka_ between egress and egress+lan); the letter in
// the interface's name is the jump it was made as (wgpke_, wgpka_, wgpkl_, wgpkp_).
function dotx(net) {                    // 10.20.30.0/24 -> 10.20.30.x (a /24); else as is
	var m = /^(\d+\.\d+\.\d+)\.0\/24$/.exec(net || '');
	return m ? m[1] + '.x' : net;
}

function lanAs(r) {
	if (r.net == '-') return _('none now');
	if (r.map == '-') return dotx(r.net);
	return _('%s here, %s to them').format(dotx(r.net), dotx(r.map));
}

function jumpRole(r, gw) {
	switch (r ? r.mode : '') {
	case 'egress':     return [ _('Using router\'s internet'), _('%s\'s devices configured to exit on this router\'s internet').format(gw) ];
	case 'egress+lan': return [ _('Using router\'s internet + uplink\'s LAN'), _('%s\'s devices configured to exit on this router\'s internet, and to reach the LAN it\'s on (%s)').format(gw, lanAs(r)) ];
	case 'lan':        return [ _('On uplink\'s LAN'), _('%s\'s devices configured to reach the LAN this router is on (%s); no internet').format(gw, lanAs(r)) ];
	case 'puck':       return [ _('On router\'s LAN'), _('%s\'s devices configured to reach this router\'s LAN (%s); no internet').format(gw, lanAs(r)) ];
	default:           return [ _('A jump'), '' ];
	}
}

// A gateway's own switches (tunnel-puck-gateway): its clients off (its jumps down, the link
// up), or its link off (the jumps with it), or back on. Each stays as set through reboots.
// No jumps (a tpk gateway: its clients exit through the link itself): no clients switch.
function gatewayButtons(gw, state, run, hasJumps) {
	function btn(label, arg, cls, ask) {
		return E('button', {
			'class': 'btn cbi-button ' + cls,
			'click': function() {
				if (ask && !confirm(ask)) return;
				return run(GATEWAY, [ gw, arg ], 3000);
			}
		}, label);
	}
	var linkOff = btn(_('Disable link'), 'link-off', 'cbi-button-reset',
		_('%s\'s link goes down, its jumps with it: its devices get no exit here, and this router isn\'t reached through %s. If this browser reaches the router through that link, the page goes away. It stays off through reboots. Continue?').format(gw, gw));
	if (state == 'link')
		return [ btn(_('Enable link'), 'on', 'cbi-button-apply') ];
	if (state == 'clients')
		return [ btn(_('Enable clients'), 'on', 'cbi-button-apply'), ' ', linkOff ];
	if (!hasJumps)
		return [ linkOff ];
	return [ btn(_('Disable clients'), 'clients-off', 'cbi-button-reset'), ' ', linkOff ];
}

function offSaid(gw, state) {
	if (state == 'link') return _('Switched off here: the link and its jumps, so %s\'s devices get no exit and the router isn\'t reached through %s. It stays off through reboots.').format(gw, gw);
	if (state == 'clients') return _('Switched off here: the jumps, so %s\'s devices get no exit (the gateway blocks them); the link stays up. It stays off through reboots.').format(gw);
	return '';
}

// One gateway: its link (this router's own connection to it), then the jumps inside it
// (how the gateway's devices get in, each for one purpose); its switches on its state line, above them.
function gatewaySection(gw, ifs, s, run) {
	var link = ifs.filter(function(l) { return l.kind == 'link'; })[0],
	    jumps = ifs.filter(function(l) { return l.kind != 'link'; });
	var titles = E('tr', { 'class': 'tr table-titles' }, [
		E('th', { 'class': 'th' }, _('What')), E('th', { 'class': 'th' }, _('Interface')),
		E('th', { 'class': 'th' }, _('State')), E('th', { 'class': 'th' }, _('Last handshake')),
		E('th', { 'class': 'th' }, _('Traffic')), E('th', { 'class': 'th' }, _('Reaches'))
	]);
	var rows = [ titles ];
	if (link)
		rows.push(E('tr', { 'class': 'tr' }, [
			E('td', { 'class': 'td' }, E('strong', _('The link'))), E('td', { 'class': 'td' }, link.name),
			E('td', { 'class': 'td' }, link.up), E('td', { 'class': 'td' }, ago(link.age)),
			E('td', { 'class': 'td' }, statsCell(s.stats[link.name])), E('td', { 'class': 'td' }, _('the gateway, %s').format(link.peer))
		]));
	jumps.forEach(function(l) {
		var role = jumpRole(s.roles[l.name], gw), idle = l.age == 'none';
		rows.push(E('tr', { 'class': 'tr' }, [
			E('td', { 'class': 'td' }, role[0]), E('td', { 'class': 'td' }, l.name),
			E('td', { 'class': 'td' }, l.up), E('td', { 'class': 'td' }, idle ? _('idle: no device using it') : ago(l.age)),
			E('td', { 'class': 'td' }, idle ? '' : statsCell(s.stats[l.name], true)), E('td', { 'class': 'td' }, role[1])
		]));
	});
	var state = s.off[gw] || 'on';
	return E('div', { 'class': 'cbi-section' }, [
		E('h3', (link ? '%s \u2014 %s'.format(gw, link.peer) : gw) + (state == 'link' ? _(' (link off)') : state == 'clients' ? _(' (clients off)') : '')),
		E('div', { 'class': 'cbi-section-descr' }, jumps.length
			? _('The link is this router\'s own connection to %s. The jumps ride inside it: each is a way in for %s\'s devices, for one purpose (their configs pick it).').format(gw, gw)
			: _('The link is this router\'s own connection to %s.').format(gw)),
		// Its state line, its switches beside it, ahead of the table.
		link ? E('div', { 'style': 'display:flex;align-items:center;justify-content:space-between;gap:1em;margin:.5em 0' }, [
			E('div', {}, state != 'on' ? E('strong', offSaid(gw, state)) : _('On: the link and its jumps are up when they can be.')),
			E('div', { 'style': 'white-space:nowrap' }, gatewayButtons(gw, state, run, jumps.length > 0))
		]) : '',
		E('table', { 'class': 'table' }, rows)
	]);
}

// The interfaces grouped by gateway (the name after wgpk*_), in the order first seen.
function gateways(s, run) {
	var order = [], by = {};
	s.links.forEach(function(l) {
		var gw = l.name.substr(l.name.indexOf('_') + 1);
		if (!by[gw]) { by[gw] = []; order.push(gw); }
		by[gw].push(l);
	});
	return order.map(function(gw) { return gatewaySection(gw, by[gw], s, run); });
}

// A status line: label, what it is now, and the buttons that change it (right-aligned).
function row(label, value, actions) {
	return E('tr', { 'class': 'tr' }, [
		E('td', { 'class': 'td left', 'width': '25%' }, label),
		E('td', { 'class': 'td left' }, value),
		E('td', { 'class': 'td', 'style': 'text-align:right;width:1%;white-space:nowrap' }, actions || '')
	]);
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

// The uplink's DHCP server, and the box it is when it's one this box joined over pucknet.
function uplinkDhcp(s) {
	var box = s.pucknet.filter(function(p) { return p.via != '-' && p.ep.replace(/:[0-9]+$/, '') == s.UPLINK_DHCP; })[0];
	return s.UPLINK_DHCP + (box ? ' \u2014 ' + _('%s, over pucknet').format(pucknetWho(box)) : '');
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

	// What the command said; a failure stays on the page (danger, no reload) so it can be read.
	run: function(cmd, args, wait) {
		return fs.exec(cmd, args).then(function(r) {
			var said = ((r.stderr || '') + (r.stdout || '')).trim();
			if (r.code !== 0) {
				ui.addNotification(null, E('p', said || _('%s failed (exit %d)').format([ cmd ].concat(args).join(' '), r.code)), 'danger');
				return;
			}
			if (said) ui.addNotification(null, E('p', said), 'info');
			return new Promise(function(done) { setTimeout(done, wait || 1500); }).then(function() { location.reload(); });
		}).catch(function(e) {
			ui.addNotification(null, E('p', e.message), 'danger');
		});
	},

	render: function(s) {
		var on = s.RUNNING == 'yes', boot = s.ENABLED == 'yes', uplink = s.PORT == 'wan', wanport = s.PORT == 'wanport', wanlan = s.PORT == 'wanlan', self = this;

		var links = s.links.length ? gateways(s, function(cmd, args, wait) { return self.run(cmd, args, wait); })
			: [ E('div', { 'class': 'cbi-section' }, [ E('h3', _('Gateways')), E('p', _('No links yet: tpk-ctl <puck> gateway add <gateway>')) ]) ];

		function btn(label, cls, click) {
			return E('button', { 'class': 'btn cbi-button ' + cls, 'click': click }, label);
		}

		// Its row: on or off, and whether it starts at boot; both switches beside them.
		var power = [
			btn(on ? _('Turn off') : _('Turn on'), on ? 'cbi-button-reset' : 'cbi-button-apply',
				function() { return self.run(SERVICE, [ on ? 'stop' : 'start' ], 4000); }), ' ',
			btn(boot ? _('Don\'t start at boot') : _('Start at boot'), '',
				function() { return self.run(SERVICE, [ boot ? 'disable' : 'enable' ]); })
		];

		// Puck DNS: the jumps' devices' DNS answered by this router (on, the default), or their own.
		var dnsOn = s.DNS != 'off';
		var dns = btn(dnsOn ? _('Turn off') : _('Turn on'), dnsOn ? 'cbi-button-reset' : 'cbi-button-apply', function() {
			return self.run(EXIT, [ 'dns', dnsOn ? 'off' : 'on' ]);
		});

		// The port's row: what it is, and the one move it can make (asked first when the
		// browser may be on that cable, or the wired uplink goes away).
		var port = (wanport || wanlan)
			? btn(wanport ? _('Make it a LAN port') : _('Back to the uplink'), '', function() {
				if (wanport && !confirm(_('The wan port (%s) becomes a second LAN port, and the uplink is Wi-Fi only. Continue?').format(s.WANPORT)))
					return;
				return self.run(PORT, [ wanport ? 'lan' : 'wan' ], 6000);
			})
			: btn(uplink ? _('Back to the LAN') : _('Make it the uplink'), '', function() {
				if (!uplink && !confirm(_('The ethernet port becomes the uplink. If this browser reaches the router through that cable, the page goes away: reach the router through a gateway\'s link afterwards. Continue?')))
					return;
				return self.run(PORT, [ uplink ? 'lan' : 'wan' ], 6000);
			});

		return E('div', { 'class': 'cbi-map' }, [
			E('h2', _('Tunnel Puck')),
			E('div', { 'class': 'cbi-map-descr' }, _('This router as a tunnel-puck: a residential exit for a WireGuard gateway\'s clients. Set up and changed with tpk-ctl from your computer; here, on and off (all of it, or one gateway\'s link or clients in its section) and the port.')),
			E('div', { 'class': 'cbi-section' }, [
				E('table', { 'class': 'table' }, [
					row(_('Tunnel Puck'), E('span', {}, [ E('strong', {}, on ? _('on') : _('off')), ', ' + (boot ? _('starts at boot') : _('stays off at boot')) ]), power),
					row(wanport || wanlan ? _('Ethernet ports') : _('Ethernet port'),
						wanport ? _('one LAN port, and the wan port (%s) for a wired uplink').format(s.WANPORT)
						: wanlan ? _('both LAN (the wan port, %s, too): the uplink is Wi-Fi only').format(s.WANPORT)
						: uplink ? portRole(s) : _('the router\'s LAN'), port),
					row(_('Puck DNS'), E('span', {}, dnsOn
						? [ E('strong', {}, _('On')), _(': devices use the tunnel puck\'s DNS (this network\'s), which works where outside DNS is blocked') ]
						: [ E('strong', {}, _('Off')), _(': devices use their own DNS, which some networks block') ]), dns),
					row(_('Uplink now'), uplinkWords(s)),
					s.UPLINK_DHCP ? row(_('Uplink\'s DHCP server'), uplinkDhcp(s)) : '',
					s.TRM_STATE !== undefined ? row(_('Wi-Fi uplink'), wifiUplink(s)) : '',
					s.PUCKNET_SLOT ? row(_('pucknet'), pucknetWords(s)) : ''
				])
			])
		].concat(links));
	},

	handleSave: null,
	handleSaveApply: null,
	handleReset: null
});
