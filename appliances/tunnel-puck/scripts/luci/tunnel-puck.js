'use strict';
'require view';
'require fs';
'require ui';

// tunnel-puck's page in LuCI (Services > Tunnel Puck): its state, on and off, at boot or
// not, and the ethernet port's role. Installed by bin/tpk-ctl; it runs only what its ACL
// allows: tunnel-puck-status, /etc/init.d/tunnel-puck and tunnel-puck-port.

var STATUS = '/usr/local/sbin/tunnel-puck-status',
    SERVICE = '/etc/init.d/tunnel-puck',
    PORT = '/usr/local/sbin/tunnel-puck-port';

function readStatus() {
	return fs.exec(STATUS).then(function(r) {
		var s = { links: [] };
		(r.stdout || '').trim().split('\n').forEach(function(line) {
			var f = line.split(' ');
			if (f[0] == 'LINK')
				s.links.push({ name: f[1], up: f[2], age: f[3], kind: f[4], peer: f.slice(5).join(' ') });
			else if (line.indexOf('=') > 0)
				s[line.substr(0, line.indexOf('='))] = line.substr(line.indexOf('=') + 1);
		});
		return s;
	});
}

function ago(age) {
	if (age == 'none') return _('never');
	var n = +age;
	if (n < 120) return n + 's ' + _('ago');
	if (n < 7200) return Math.floor(n / 60) + 'm ' + _('ago');
	return Math.floor(n / 3600) + 'h ' + _('ago');
}

function row(label, value) {
	return E('tr', { 'class': 'tr' }, [ E('td', { 'class': 'td left', 'width': '33%' }, label), E('td', { 'class': 'td left' }, value) ]);
}

return view.extend({
	load: readStatus,

	run: function(cmd, args, wait) {
		return fs.exec(cmd, args).then(function(r) {
			var said = ((r.stderr || '') + (r.stdout || '')).trim();
			if (said) ui.addNotification(null, E('p', said), 'info');
			return new Promise(function(done) { setTimeout(done, wait || 1500); });
		}).catch(function(e) {
			ui.addNotification(null, E('p', e.message), 'danger');
		}).then(function() { location.reload(); });
	},

	render: function(s) {
		var on = s.RUNNING == 'yes', boot = s.ENABLED == 'yes', uplink = s.PORT == 'wan', wanport = s.PORT == 'wanport', wanlan = s.PORT == 'wanlan', self = this;

		var links = E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th' }, _('Interface')), E('th', { 'class': 'th' }, _('What')),
				E('th', { 'class': 'th' }, _('State')), E('th', { 'class': 'th' }, _('Last handshake')),
				E('th', { 'class': 'th' }, _('Other end'))
			])
		].concat(s.links.length ? s.links.map(function(l) {
			return E('tr', { 'class': 'tr' }, [
				E('td', { 'class': 'td' }, l.name),
				E('td', { 'class': 'td' }, l.kind == 'link' ? _('the link to a gateway') : _('a jump (the gateway\'s way in)')),
				E('td', { 'class': 'td' }, l.up), E('td', { 'class': 'td' }, ago(l.age)), E('td', { 'class': 'td' }, l.peer)
			]);
		}) : [ E('tr', { 'class': 'tr' }, [ E('td', { 'class': 'td', 'colspan': 5 }, _('No links yet: tpk-ctl <puck> gateway add <gateway>')) ]) ]));

		var buttons = E('div', { 'class': 'cbi-page-actions' }, [
			E('button', {
				'class': 'btn cbi-button ' + (on ? 'cbi-button-reset' : 'cbi-button-apply'),
				'click': function() { return self.run(SERVICE, [ on ? 'stop' : 'start' ], 4000); }
			}, on ? _('Turn off') : _('Turn on')), ' ',
			E('button', {
				'class': 'btn cbi-button',
				'click': function() { return self.run(SERVICE, [ boot ? 'disable' : 'enable' ]); }
			}, boot ? _('Don\'t start at boot') : _('Start at boot')), ' ',
			(wanport || wanlan) ? E('button', {
				'class': 'btn cbi-button',
				'click': function() {
					if (wanport && !confirm(_('The wan port (%s) becomes a second LAN port, and the uplink is Wi-Fi only. Continue?').format(s.WANPORT)))
						return;
					return self.run(PORT, [ wanport ? 'lan' : 'wan' ], 6000);
				}
			}, wanport ? _('Wan port: make it a LAN port') : _('Wan port: back to the uplink')) : E('button', {
				'class': 'btn cbi-button',
				'click': function() {
					if (!uplink && !confirm(_('The ethernet port becomes the uplink. If this browser reaches the router through that cable, the page goes away: reach the router through a gateway\'s link afterwards. Continue?')))
						return;
					return self.run(PORT, [ uplink ? 'lan' : 'wan' ], 6000);
				}
			}, uplink ? _('Ethernet: back to the LAN') : _('Ethernet: make it the uplink'))
		]);

		return E('div', { 'class': 'cbi-map' }, [
			E('h2', _('Tunnel Puck')),
			E('div', { 'class': 'cbi-map-descr' }, _('This router as a tunnel-puck: a residential exit for a WireGuard gateway\'s clients. Set up and changed with tpk-ctl from your computer; here, on and off and the port.')),
			E('div', { 'class': 'cbi-section' }, [
				E('table', { 'class': 'table' }, [
					row(_('Tunnel Puck'), on ? _('on') : _('off')),
					row(_('At boot'), boot ? _('starts') : _('stays off')),
					row(_('Ethernet ports'), wanport ? _('one LAN port, and the wan port (%s) for a wired uplink').format(s.WANPORT)
					: wanlan ? _('both LAN (the wan port, %s, too): the uplink is Wi-Fi only').format(s.WANPORT)
					: uplink ? _('the uplink') : _('the router\'s LAN')),
					row(_('Uplink now'), s.UPLINK || _('none'))
				])
			]),
			E('div', { 'class': 'cbi-section' }, [ E('h3', _('Links and jumps')), links ]),
			buttons
		]);
	},

	handleSave: null,
	handleSaveApply: null,
	handleReset: null
});
