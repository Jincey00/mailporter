/* mailporter web UI — vanilla JS. */
(() => {
  const csrf = document.querySelector('meta[name="csrf"]')?.content || '';
  const page = document.body.dataset.page || '';

  async function api(path, options = {}) {
    const opts = { ...options };
    opts.headers = { ...(opts.headers || {}) };
    if (opts.body && typeof opts.body !== 'string') {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.body);
    }
    if (!opts.method || opts.method !== 'GET') {
      opts.headers['X-CSRF-Token'] = csrf;
    }
    const res = await fetch(path, opts);
    let data = null;
    try { data = await res.json(); } catch { /* non-JSON */ }
    if (!res.ok) {
      const msg = (data && (data.detail || data.error)) || `HTTP ${res.status}`;
      throw new Error(msg);
    }
    return data;
  }

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else node.setAttribute(k, v);
    }
    for (const c of children) node.appendChild(c);
    return node;
  }

  function showBanner(msg, box) {
    const b = box || document.getElementById('banner');
    if (!b) { alert(msg); return; }
    b.textContent = msg;
    b.classList.remove('hidden');
  }

  // ------------------------------------------------------------------ dashboard
  async function loadConnections() {
    const data = await api('/api/connections');
    if (page === 'dashboard') {
      if (!data.config_ok) {
        showBanner('No API credentials configured. Visit Settings first.');
      }
      renderAccounts('ms', data.microsoft);
      renderAccounts('g', data.google);
      if (data.active_job) showBanner('A migration is currently running — see its progress page.');
    }
    return data;
  }

  function renderAccounts(prefix, users) {
    const list = document.getElementById(prefix + '-list');
    list.innerHTML = '';
    if (!users.length) {
      list.appendChild(el('li', { text: 'Not connected yet', class: 'muted' }));
      return;
    }
    for (const u of users) {
      const btn = el('button', { class: 'revoke', text: 'Remove', type: 'button' });
      btn.addEventListener('click', async () => {
        try {
          await api('/api/' + (prefix === 'ms' ? 'msauth' : 'gauth') + '/revoke',
            { method: 'POST', body: { user: u } });
          loadConnections();
        } catch (e) { alert(e.message); }
      });
      list.appendChild(el('li', {}, [el('span', { text: u }), btn]));
    }
  }

  function initDashboard() {
    loadConnections().catch(e => showBanner(e.message));

    const form = document.getElementById('ms-connect');
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const user = document.getElementById('ms-user').value.trim();
      try {
        const res = await api('/api/msauth/start', { method: 'POST', body: { user } });
        if (res.already) { loadConnections(); return; }
        const box = document.getElementById('ms-code');
        box.classList.remove('hidden');
        box.innerHTML = '';
        box.appendChild(el('div', { text: 'Open ' + res.verification_uri + ' and enter:' }));
        box.appendChild(el('div', { class: 'code', text: res.user_code }));
        box.appendChild(el('div', { class: 'muted', text: res.message || '' }));
        pollMsFlow(res.id, box);
      } catch (e) { showBanner(e.message); }
    });

    const gform = document.getElementById('g-connect');
    gform.addEventListener('submit', (ev) => {
      ev.preventDefault();
      const user = document.getElementById('g-user').value.trim();
      window.location.href = '/api/gauth/start?user=' + encodeURIComponent(user) + '&next=/';
    });
  }

  function pollMsFlow(id, box) {
    const t = setInterval(async () => {
      try {
        const st = await api('/api/msauth/status?id=' + encodeURIComponent(id));
        if (st.status === 'done') {
          clearInterval(t);
          box.innerHTML = '';
          box.appendChild(el('div', { text: 'Signed in' + (st.user ? ' as ' + st.user : '') + '.', class: 'muted' }));
          loadConnections();
        } else if (st.status === 'error') {
          clearInterval(t);
          box.innerHTML = '';
          box.appendChild(el('div', { text: st.error, class: 'banner' }));
        }
      } catch (e) {
        clearInterval(t);
        box.innerHTML = '';
        box.appendChild(el('div', { text: e.message, class: 'banner' }));
      }
    }, 3000);
  }

  // ------------------------------------------------------------------ migrate
  function initMigrate() {
    const hotmail = document.getElementById('hotmail');
    const gmail = document.getElementById('gmail');
    loadConnections().then((data) => {
      const warn = document.getElementById('config-warning');
      if (!data.config_ok) {
        warn.textContent = 'No API credentials configured. Visit Settings first.';
        warn.classList.remove('hidden');
      }
      for (const u of data.microsoft) hotmail.appendChild(el('option', { value: u, text: u }));
      for (const u of data.google) gmail.appendChild(el('option', { value: u, text: u }));
      if (!data.microsoft.length) hotmail.innerHTML = '<option value="">No Microsoft account connected</option>';
      if (!data.google.length) gmail.innerHTML = '<option value="">No Google account connected</option>';
    }).catch(e => showBanner(e.message, document.getElementById('config-warning')));

    const form = document.getElementById('migrate-form');
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const btn = document.getElementById('start-btn');
      btn.disabled = true;
      const msg = document.getElementById('migrate-msg');
      try {
        const res = await api('/api/migrate/create', {
          method: 'POST',
          body: {
            hotmail: hotmail.value,
            gmail: gmail.value,
            use_rules: document.getElementById('do-rules').checked,
            do_contacts: document.getElementById('do-contacts').checked,
            exclude: document.getElementById('exclude').value,
          },
        });
        window.location.href = '/progress/' + res.job_id;
      } catch (e) {
        msg.textContent = e.message;
        btn.disabled = false;
      }
    });
  }

  // ------------------------------------------------------------------ progress
  function initProgress() {
    const jobId = document.getElementById('job-id').textContent;
    const foldersBox = document.getElementById('folders');
    const contactsEl = document.getElementById('contacts');
    const rulesEl = document.getElementById('rules');
    const phaseEl = document.getElementById('phase');
    const stopBtn = document.getElementById('stop-btn');
    const folders = {};

    stopBtn.addEventListener('click', async () => {
      try {
        await api('/api/jobs/' + encodeURIComponent(jobId) + '/stop', { method: 'POST' });
        stopBtn.disabled = true;
        stopBtn.textContent = 'Stopping…';
      } catch (e) { alert(e.message); }
    });

    const t = setInterval(async () => {
      let snap;
      try { snap = await api('/api/jobs/' + encodeURIComponent(jobId)); }
      catch (e) {
        clearInterval(t);
        document.getElementById('error-box').textContent = e.message;
        document.getElementById('error-box').classList.remove('hidden');
        return;
      }
      for (const ev of snap.events) renderEvent(ev);

      if (snap.state === 'done') {
        clearInterval(t);
        const box = document.getElementById('done-box');
        box.classList.remove('hidden');
        const errs = snap.events.filter(e => e.type === 'job_end' && e.state === 'error');
        if (errs.length) {
          box.textContent = 'Migration failed: ' + (errs[0].error || 'unknown error');
          box.style.background = '#ffe9e6';
          box.style.borderColor = '#f3b7ad';
        } else {
          box.textContent = 'Migration finished.';
        }
        document.getElementById('done-link').classList.remove('hidden');
        stopBtn.disabled = true;
      }
    }, 1500);

    function renderEvent(ev) {
      if (ev.type === 'phase') {
        phaseEl.textContent = phaseLabel(ev.phase);
        if (ev.phase === 'mail' && ev.total_folders) {
          phaseEl.textContent += ' — ' + ev.total_folders + ' folders';
        }
      } else if (ev.type === 'folder_start') {
        const bar = el('div', { class: 'bar' }, [el('div')]);
        const box = el('div', { class: 'folder' }, [
          el('div', { class: 'name', text: ev.folder }),
          el('span', { class: 'meta', text: '0 / ' + ev.total }),
          bar,
        ]);
        foldersBox.appendChild(box);
        folders[ev.folder] = { bar: bar.firstChild, meta: box.querySelector('.meta'), total: ev.total };
      } else if (ev.type === 'folder_progress') {
        const f = folders[ev.folder];
        if (!f) return;
        f.meta.textContent = ev.done + ' / ' + ev.total + ' (' + ev.migrated + ' imported)';
        f.bar.style.width = f.total ? (100 * ev.done / f.total).toFixed(1) + '%' : '100%';
      } else if (ev.type === 'folder_done') {
        const f = folders[ev.folder];
        if (!f) return;
        f.bar.style.width = '100%';
        f.bar.parentElement.classList.add('done');
        const r = ev.report;
        f.meta.textContent = r.migrated + ' imported, ' + r.skipped_dup + ' skipped (dup), '
          + r.errors + ' failed';
      } else if (ev.type === 'contacts_progress') {
        contactsEl.textContent = 'Contacts: ' + ev.added + ' added, ' + ev.skipped + ' skipped';
      } else if (ev.type === 'rules_done') {
        rulesEl.textContent = 'Filters created: ' + ev.created;
      } else if (ev.type === 'done') {
        const r = ev.report;
        if (!r.ok && r.error) {
          phaseEl.textContent = 'Failed: ' + r.error;
        }
      }
    }

    function phaseLabel(p) {
      return { inventory: 'Scanning folders', mail: 'Importing mail', contacts: 'Migrating contacts', rules: 'Creating filters' }[p] || p;
    }
  }

  // ------------------------------------------------------------------ rules
  const MATCH_OPTS = ['any', 'from', 'to', 'subject', 'has_word', 'has_attachment', 'size_over_kb'];
  const ACTION_OPTS = ['archive', 'mark_read', 'star', 'move', 'label', 'forward', 'delete'];

  function initRules() {
    const body = document.getElementById('rules-body');
    let rules = [];

    loadRules();
    async function loadRules() {
      try {
        const data = await api('/api/rules');
        rules = data.rules || [];
        render();
      } catch (e) { document.getElementById('rules-msg').textContent = e.message; }
    }

    function rowHtml(r, idx) {
      const tr = el('tr');
      const match = el('select');
      for (const m of MATCH_OPTS) match.appendChild(el('option', { value: m, text: m }));
      match.value = r.match_type || 'any';
      const value = el('input', { type: 'text', value: r.value || '' });
      const action = el('select');
      for (const a of ACTION_OPTS) action.appendChild(el('option', { value: a, text: a }));
      action.value = r.action || 'label';
      const folder = el('input', { type: 'text', value: r.folder || '' });
      const forward = el('input', { type: 'text', value: r.forward_to || '' });
      const del = el('button', { type: 'button', class: 'secondary', text: '✕' });
      del.addEventListener('click', () => { rules.splice(idx, 1); render(); });

      for (const input of [match, value, action, folder, forward]) {
        input.addEventListener('change', () => {
          rules[idx] = {
            match_type: match.value, value: value.value, action: action.value,
            folder: folder.value, forward_to: forward.value,
          };
        });
      }
      tr.appendChild(el('td', {}, [match]));
      tr.appendChild(el('td', {}, [value]));
      tr.appendChild(el('td', {}, [action]));
      tr.appendChild(el('td', {}, [folder]));
      tr.appendChild(el('td', {}, [forward]));
      tr.appendChild(el('td', {}, [del]));
      return tr;
    }

    function render() {
      body.innerHTML = '';
      rules.forEach((r, i) => body.appendChild(rowHtml(r, i)));
      if (!rules.length) {
        body.appendChild(el('tr', {}, [el('td', { colspan: '6', class: 'muted', text: 'No rules yet — add one below.' })]));
      }
    }

    document.getElementById('rules-add').addEventListener('click', () => {
      rules.push({ match_type: 'from', value: '', action: 'label', folder: '', forward_to: '' });
      render();
    });

    document.getElementById('rules-save').addEventListener('click', async () => {
      const msg = document.getElementById('rules-msg');
      msg.textContent = '';
      try {
        const res = await api('/api/rules/save', { method: 'POST', body: { rows: rules } });
        msg.textContent = 'Saved ' + res.count + ' rule(s) to ' + res.path;
      } catch (e) { msg.textContent = e.message; }
    });

    document.getElementById('rules-upload').addEventListener('click', async () => {
      const file = document.getElementById('rules-file').files[0];
      if (!file) return;
      const content = await file.text();
      try {
        const res = await api('/api/rules/upload', { method: 'POST', body: { content } });
        rules = (await api('/api/rules')).rules || [];
        render();
        document.getElementById('rules-msg').textContent = 'Uploaded ' + res.count + ' rule(s)';
      } catch (e) { document.getElementById('rules-msg').textContent = e.message; }
    });
  }

  // ------------------------------------------------------------------ history
  function initHistory() {
    api('/api/history').then((data) => {
      const body = document.getElementById('history-body');
      body.innerHTML = '';
      if (!data.history.length) {
        body.appendChild(el('tr', {}, [el('td', { colspan: '9', class: 'muted', text: 'No migrations yet.' })]));
        return;
      }
      for (const r of data.history) {
        const when = r.run_at ? new Date(r.run_at).toLocaleString() : '—';
        const status = r.stopped ? 'Stopped' : (r.errors ? r.errors + ' error(s)' : 'OK');
        body.appendChild(el('tr', {}, [
          el('td', { text: when }),
          el('td', { text: r.hotmail }),
          el('td', { text: r.gmail }),
          el('td', { text: String(r.folders) }),
          el('td', { text: String(r.migrated) }),
          el('td', { text: String(r.contacts_added) }),
          el('td', { text: String(r.filters_created) }),
          el('td', { text: String(r.errors) }),
          el('td', { text: status }),
        ]));
      }
    }).catch(e => showBanner(e.message, document.getElementById('history-body')));
  }

  // ------------------------------------------------------------------ settings
  function initSettings() {
    api('/api/settings').then((data) => {
      if (data.exists) {
        document.getElementById('ms-client-id').value = data.ms_client_id;
        document.getElementById('ms-authority').value = data.ms_authority;
        document.getElementById('g-client-id').value = data.g_client_id;
        if (data.g_client_secret) {
          document.getElementById('g-client-secret').placeholder = 'Saved (' + data.g_client_secret + ') — leave as-is to keep';
        }
      }
    }).catch(() => {});

    const form = document.getElementById('settings-form');
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const msg = document.getElementById('settings-msg');
      const secret = document.getElementById('g-client-secret');
      const saved = secret.value.trim();
      const isMasked = saved.startsWith('*');
      try {
        const res = await api('/api/settings/save', {
          method: 'POST',
          body: {
            microsoft: {
              client_id: document.getElementById('ms-client-id').value.trim(),
              authority: document.getElementById('ms-authority').value.trim(),
            },
            google: {
              client_id: document.getElementById('g-client-id').value.trim(),
              client_secret: isMasked ? '' : saved,
            },
          },
        });
        msg.textContent = 'Saved.';
        secret.value = '';
        secret.placeholder = 'Saved — leave as-is to keep';
      } catch (e) { msg.textContent = e.message; }
    });

    const test = (side) => api('/api/settings/test', { method: 'POST', body: { side } })
      .then(r => { document.getElementById('settings-msg').textContent = r.detail; })
      .catch(e => { document.getElementById('settings-msg').textContent = e.message; });
    document.getElementById('test-ms').addEventListener('click', () => test('microsoft'));
    document.getElementById('test-g').addEventListener('click', () => test('google'));
  }

  // ------------------------------------------------------------------ boot
  if (page === 'dashboard') initDashboard();
  else if (page === 'migrate') initMigrate();
  else if (page === 'progress') initProgress();
  else if (page === 'rules') initRules();
  else if (page === 'history') initHistory();
  else if (page === 'settings') initSettings();
})();