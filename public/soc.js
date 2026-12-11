(function () {
  'use strict';

  const TOKEN_KEY = 'igyr_soc_token';
  const ADMIN_TOKEN_KEY = 'igyr_soc_admin_token';
  const THEME_KEY = 'igyr_soc_theme';
  let socToken = sessionStorage.getItem(TOKEN_KEY) || '';
  let socAdminToken = sessionStorage.getItem(ADMIN_TOKEN_KEY) || '';
  let latestData = null;
  let adminData = null;
  let currentAdminTab = 'institutes';
  let pendingResetInstId = '';
  let pendingDelInstId = '';
  let pollTimer = null;
  let maintMsgDirty = false;
  let maintProgDirty = false;

  function applyTheme(theme) {
    const clean = theme === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', clean);
    try { localStorage.setItem(THEME_KEY, clean); } catch (e) {}
    const label = clean === 'light' ? '🌙 Dark Mode' : '☀️ White Mode';
    ['socThemeLoginBtn', 'socThemeTopBtn'].forEach(id => {
      const btn = document.getElementById(id);
      if (btn) btn.textContent = label;
    });
  }

  function toggleSocTheme() {
    const cur = document.documentElement.getAttribute('data-theme') || 'dark';
    applyTheme(cur === 'light' ? 'dark' : 'light');
  }

  applyTheme(localStorage.getItem(THEME_KEY) || 'dark');

  function esc(s) {
    return String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  }

  function fmtBytes(b) {
    const n = Number(b) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(2) + ' KB';
    if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(2) + ' MB';
    return (n / (1024 * 1024 * 1024)).toFixed(3) + ' GB';
  }

  function showToast(msg) {
    const t = document.getElementById('socToast');
    if (!t) return;
    t.textContent = msg;
    t.classList.add('show');
    setTimeout(() => t.classList.remove('show'), 3200);
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
    if (socToken) headers['X-SOC-Token'] = socToken;
    if (socAdminToken) headers['X-SOC-Admin-Token'] = socAdminToken;
    const res = await fetch(path, Object.assign({}, opts, { headers, cache: 'no-store' }));
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 && path !== '/api/soc/login' && path !== '/api/soc/admin-login') {
      if (path.startsWith('/api/soc/admin/') && data.error !== 'SOC authentication required.') {
        lockSuperAdminPanel();
        openAdminLoginModal();
        throw new Error('Super Admin session expired');
      }
      socLogout();
      throw new Error('Session expired');
    }
    return { res, data };
  }

  function updateAdminNavButtons() {
    const adminOpen = document.getElementById('socAdminView')?.style.display !== 'none';
    const loginBtn = document.getElementById('socAdminLoginBtn');
    const backBtn = document.getElementById('socBackMonitorBtn');
    const lockBtn = document.getElementById('socLockAdminBtn');
    if (loginBtn) {
      loginBtn.textContent = socAdminToken ? '👑 Super Admin Panel' : '🔐 Admin Login';
      loginBtn.style.display = adminOpen ? 'none' : 'inline-flex';
    }
    if (backBtn) backBtn.style.display = adminOpen ? 'inline-flex' : 'none';
    if (lockBtn) lockBtn.style.display = socAdminToken ? 'inline-flex' : 'none';
  }

  function showApp() {
    document.getElementById('socLoginView').style.display = 'none';
    document.getElementById('socAppView').style.display = 'block';
    showSocMonitor();
    refreshOverview(true);
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(() => refreshOverview(false), 4500);
  }

  function showLogin() {
    if (pollTimer) clearInterval(pollTimer);
    document.getElementById('socAppView').style.display = 'none';
    document.getElementById('socLoginView').style.display = 'flex';
  }

  async function socLogin() {
    const uid = document.getElementById('socUid').value.trim();
    const pw = document.getElementById('socPw').value;
    const err = document.getElementById('socLoginErr');
    err.textContent = 'Verifying operator credentials...';
    try {
      const { res, data } = await api('/api/soc/login', {
        method: 'POST',
        body: JSON.stringify({ uid, pw })
      });
      if (res.ok && data.ok && data.token) {
        socToken = data.token;
        sessionStorage.setItem(TOKEN_KEY, socToken);
        err.textContent = '';
        showApp();
      } else {
        err.textContent = data.error || 'Authentication failed';
      }
    } catch (e) {
      err.textContent = 'Connection error: ' + e.message;
    }
  }

  function socLogout() {
    socToken = '';
    socAdminToken = '';
    adminData = null;
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(ADMIN_TOKEN_KEY);
    showLogin();
  }

  function renderInstituteTable() {
    const tbody = document.getElementById('instUsageBody');
    if (!tbody || !latestData) return;
    const term = (document.getElementById('instFilterInput').value || '').trim().toLowerCase();
    const insts = (latestData.database.institutes || []).filter(
      i => !term || i.name.toLowerCase().includes(term) || i.id.toLowerCase().includes(term)
    );

    if (!insts.length) {
      tbody.innerHTML = '<tr><td colspan="10" class="muted-cell">No institutes registered yet.</td></tr>';
      return;
    }

    tbody.innerHTML = insts.map(i => `
      <tr>
        <td><b>${esc(i.name)}</b><div class="text-muted" style="font-size:11px">${esc(i.id)} • ${esc(i.loc)}</div></td>
        <td><b>${i.students}</b> <span class="text-muted" style="font-size:11px">(${fmtBytes(i.photo_bytes)})</span></td>
        <td>${i.teachers}</td>
        <td>${i.classes} / ${i.subjects}</td>
        <td>${i.attendance} <span class="text-muted" style="font-size:11px">(+${i.teacher_attendance} fac)</span></td>
        <td>${i.payments} / ${i.fee_bills}</td>
        <td>${i.materials} <span class="text-muted" style="font-size:11px">(${fmtBytes(i.material_bytes)})</span></td>
        <td><b>${i.total_records}</b></td>
        <td><b class="text-accent">${fmtBytes(i.total_bytes)}</b></td>
        <td style="min-width:100px">
          <div style="font-size:12px;font-weight:700">${i.share_percent}%</div>
          <div class="progress-track" style="margin:4px 0 0;height:5px"><div class="progress-fill" style="width:${Math.min(100, i.share_percent)}%"></div></div>
        </td>
      </tr>
    `).join('');
  }

  function renderOverview(d) {
    latestData = d;
    const ms = d.main_server || {};
    const db = d.database || {};
    const ctrl = d.controls || {};
    const audit = db.security_audit || {};

    // Topbar
    document.getElementById('socTargetLabel').textContent = `Monitoring 1st Server: ${ms.url || '--'}`;
    const pill = document.getElementById('socServerStatusPill');
    pill.className = 'status-pill ' + (ms.online ? 'online' : 'offline');
    pill.textContent = ms.online ? `● 1st Server Online (${ms.latency_ms} ms)` : '● 1st Server Offline';
    document.getElementById('socDbEnginePill').textContent = `DB: ${db.db_engine || '--'}`;
    document.getElementById('socPulseDot').style.background = ms.online ? 'var(--green)' : 'var(--red)';

    // KPIs
    document.getElementById('kpiServerState').textContent = ms.online ? 'ONLINE' : 'OFFLINE';
    document.getElementById('kpiServerState').style.color = ms.online ? 'var(--green)' : 'var(--red)';
    document.getElementById('kpiServerMeta').textContent = ms.online
      ? `Ping ${ms.latency_ms} ms • Uptime ${ms.uptime_seconds ?? '-'}s • HTTP ${ms.status_code}`
      : (ms.error || 'Target unreachable');

    const effectiveBytes = db.effective_used_bytes || db.total_bytes || 0;
    const quotaGb = db.quota_gb || 5;
    document.getElementById('kpiDbUsed').textContent = fmtBytes(effectiveBytes);
    document.getElementById('kpiDbBar').style.width = `${Math.max(1, Math.min(100, db.usage_percent || 0))}%`;
    document.getElementById('kpiDbMeta').textContent = `${db.used_mb || 0} MB / ${quotaGb} GB (${db.quota_mb || 5120} MB • ${db.usage_percent || 0}%) • Payload ${fmtBytes(db.total_bytes || 0)} • ${db.total_rows || 0} rows`;

    const totalStu = (db.tables || []).find(t => t.table === 'students')?.rows || 0;
    const totalFac = audit.role_counts?.teacher || 0;
    document.getElementById('kpiInstCount').textContent = `${db.total_institutes || 0} Institutes`;
    document.getElementById('kpiFootprintMeta').textContent = `${totalStu} students • ${totalFac} faculty • ${audit.active_monitors || 0} monitors`;

    document.getElementById('kpiSecScore').textContent = `${d.security_score || 0}%`;
    document.getElementById('kpiSecMeta').textContent = `${(ms.active_locked_ips || []).length} locked IPs • ${ms.active_otp_sessions || 0} active OTPs • ${(ctrl.blocked_ips || []).length} blocked IPs`;

    // Switches
    const maintBtn = document.getElementById('maintToggleBtn');
    const maintOn = !!ctrl.maintenance_mode;
    maintBtn.textContent = maintOn ? 'ON (LOCKED)' : 'OFF (LIVE)';
    maintBtn.className = 'switch-btn ' + (maintOn ? 'maint-on' : 'off');
    const maintInp = document.getElementById('maintMsgInput');
    if (maintInp && document.activeElement !== maintInp && !maintMsgDirty) {
      maintInp.value = ctrl.maintenance_message || '';
    }
    const progVal = Math.max(0, Math.min(100, parseInt(ctrl.maintenance_progress || 0, 10) || 0));
    const progRange = document.getElementById('maintProgRange');
    const progInp = document.getElementById('maintProgInput');
    if (document.activeElement !== progRange && document.activeElement !== progInp && !maintProgDirty) {
      syncMaintProgUI(progVal, false);
    }

    const fpBtn = document.getElementById('fpToggleBtn');
    const fpOn = ctrl.forgot_password_enabled !== false;
    fpBtn.textContent = fpOn ? 'ON' : 'OFF';
    fpBtn.className = 'switch-btn ' + (fpOn ? 'on' : 'off');

    const targetInp = document.getElementById('targetUrlInput');
    if (document.activeElement !== targetInp && !targetInp.value) {
      targetInp.value = ms.url || '';
    }

    renderInstituteTable();

    document.getElementById('tablesBreakdownBody').innerHTML = (db.tables || []).map(t => `
      <tr>
        <td><b>${esc(t.label)}</b><div class="text-muted" style="font-size:11px;font-family:monospace">${esc(t.table)}</div></td>
        <td>${t.rows}</td>
        <td><b class="text-accent">${fmtBytes(t.bytes)}</b></td>
        <td>${fmtBytes(t.avg_bytes)}</td>
      </tr>
    `).join('');

    document.getElementById('securityChecksList').innerHTML = (d.security_checks || []).map(c => `
      <div class="check-row">
        <div><span>${c.passed ? '✅' : '⚠️'}</span> <b>${esc(c.name)}</b></div>
        <span class="check-detail">${esc(c.detail)}</span>
      </div>
    `).join('');

    document.getElementById('passwordAuditSummary').innerHTML =
      `<b>Credential Audit:</b> ${audit.total_users || 0} total accounts (${audit.hashed_passwords || 0} PBKDF2 hashed, ${audit.plain_passwords || 0} plaintext user IDs/passwords). Super Admin Encryption: <b>${audit.super_admin_hashed ? 'Active' : 'Check Needed'}</b>.`;

    const locks = ms.active_locked_ips || [];
    document.getElementById('activeLocksList').innerHTML = locks.length
      ? locks.map(l => `<span class="ip-chip">🔒 ${esc(l.ip)} (${l.remaining_seconds}s) <button onclick="unlockRateLimit('${esc(l.ip)}')">Unlock</button></span>`).join('')
      : '<span class="text-muted" style="font-size:12.5px">No IPs currently rate-limit locked.</span>';

    const blocked = ctrl.blocked_ips || [];
    document.getElementById('blockedIpsList').innerHTML = blocked.length
      ? blocked.map(ip => `<span class="ip-chip">🚫 ${esc(ip)} <button onclick="unblockIp('${esc(ip)}')">Unblock</button></span>`).join('')
      : '<span class="text-muted" style="font-size:12.5px">No blocked IPs configured.</span>';

    const logs = d.logs || [];
    document.getElementById('securityLogsBody').innerHTML = logs.length
      ? logs.map(lg => `
        <tr>
          <td class="text-muted" style="white-space:nowrap;font-size:11.5px">${esc(lg.timestamp)}</td>
          <td><span class="sev-badge sev-${esc(lg.severity)}">${esc(lg.severity)}</span></td>
          <td><b style="font-family:monospace;font-size:12px">${esc(lg.event_type)}</b></td>
          <td style="font-family:monospace;font-size:12px">${esc(lg.ip || '-')}</td>
          <td>${esc(lg.user_id || '-')}</td>
          <td class="text-sub" style="font-size:12px">${esc(lg.details || '')}</td>
        </tr>
      `).join('')
      : '<tr><td colspan="6" class="muted-cell">No security events recorded yet.</td></tr>';
  }

  async function probeMainFromBrowser(data) {
    const ms = data && data.main_server;
    if (!ms || ms.online || !ms.url) return data;
    try {
      const t0 = performance.now();
      const hRes = await fetch(`${ms.url}/api/health?_t=${Date.now()}`, { cache: 'no-store' });
      if (!hRes.ok) return data;
      const hJson = await hRes.json();
      const latency = Math.round((performance.now() - t0) * 10) / 10;
      if (hJson && hJson.status === 'online') {
        ms.online = true;
        ms.status_code = hRes.status;
        ms.latency_ms = latency;
        ms.database = hJson.database || ms.database;
        ms.error = '';
        const cc = (hRes.headers.get('cache-control') || '').toLowerCase();
        ms.headers_audit = ms.headers_audit || {};
        if (cc) {
          ms.headers_audit.cache_control = hRes.headers.get('cache-control');
          ms.headers_audit.no_store_cache = cc.includes('no-store');
        }
        try {
          const tRes = await fetch(`${ms.url}/api/soc/telemetry?_t=${Date.now()}`, { cache: 'no-store' });
          if (tRes.ok) {
            const tJson = await tRes.json();
            if (tJson && tJson.ok) {
              ms.uptime_seconds = tJson.uptime_seconds;
              ms.active_locked_ips = tJson.active_locked_ips || [];
              ms.active_otp_sessions = tJson.active_otp_sessions || 0;
            }
          }
        } catch (e) {}

        const checks = data.security_checks || [];
        checks.forEach(c => {
          if (c.name === '1st Server Reachable') {
            c.passed = true;
            c.detail = `${latency} ms (Browser live probe)`;
          }
          if (c.name === 'Anti-Cache no-store Headers' && ms.headers_audit.no_store_cache) {
            c.passed = true;
            c.detail = ms.headers_audit.cache_control;
          }
        });
        if (checks.length) {
          const passed = checks.filter(c => c.passed).length;
          data.security_score = Math.round((passed / checks.length) * 100);
        }
      }
    } catch (e) {}
    return data;
  }

  async function refreshOverview(manual) {
    try {
      const { res, data } = await api('/api/soc/overview');
      if (res.ok && data.ok) {
        await probeMainFromBrowser(data);
        renderOverview(data);
        if (manual) showToast('SOC telemetry synchronized');
      }
    } catch (e) {
      if (manual) showToast('Sync warning: ' + e.message);
    }
  }

  function syncMaintProgUI(val, fromUser = true) {
    if (fromUser) maintProgDirty = true;
    let n = parseInt(val, 10);
    if (isNaN(n)) n = 0;
    n = Math.max(0, Math.min(100, n));
    const rng = document.getElementById('maintProgRange');
    const inp = document.getElementById('maintProgInput');
    const bdg = document.getElementById('maintProgBadge');
    if (rng && document.activeElement !== rng) rng.value = n;
    if (inp && document.activeElement !== inp) inp.value = n;
    if (bdg) bdg.textContent = `${n}%`;
    return n;
  }

  async function toggleMaintenance() {
    if (!latestData) return;
    const nextState = !latestData.controls.maintenance_mode;
    const message = document.getElementById('maintMsgInput').value.trim();
    const progress = syncMaintProgUI(document.getElementById('maintProgInput').value, false);
    const { res, data } = await api('/api/soc/controls/maintenance', {
      method: 'POST',
      body: JSON.stringify({ enabled: nextState, message, progress })
    });
    if (res.ok && data.ok) {
      maintMsgDirty = false;
      maintProgDirty = false;
      showToast(`Maintenance Mode turned ${nextState ? 'ON' : 'OFF'}`);
      refreshOverview(false);
    }
  }

  async function saveMaintenanceMsg() {
    if (!latestData) return;
    const message = document.getElementById('maintMsgInput').value.trim();
    const progress = syncMaintProgUI(document.getElementById('maintProgInput').value, false);
    const { res, data } = await api('/api/soc/controls/maintenance', {
      method: 'POST',
      body: JSON.stringify({ enabled: !!latestData.controls.maintenance_mode, message, progress })
    });
    if (res.ok && data.ok) {
      maintMsgDirty = false;
      maintProgDirty = false;
      showToast('Maintenance message updated');
      refreshOverview(false);
    }
  }

  async function saveMaintenanceProgress(explicitVal) {
    if (!latestData) return;
    const raw = explicitVal !== undefined ? explicitVal : document.getElementById('maintProgInput').value;
    const progress = syncMaintProgUI(raw, false);
    const message = document.getElementById('maintMsgInput').value.trim();
    const { res, data } = await api('/api/soc/controls/maintenance', {
      method: 'POST',
      body: JSON.stringify({ enabled: !!latestData.controls.maintenance_mode, message, progress })
    });
    if (res.ok && data.ok) {
      maintMsgDirty = false;
      maintProgDirty = false;
      showToast(`System update progress set to ${progress}%`);
      refreshOverview(false);
    }
  }

  function setMaintenancePreset(val) {
    syncMaintProgUI(val);
    saveMaintenanceProgress(val);
  }

  async function toggleForgotPassword() {
    if (!latestData) return;
    const current = latestData.controls.forgot_password_enabled !== false;
    const nextState = !current;
    const { res, data } = await api('/api/soc/controls/forgot-password', {
      method: 'POST',
      body: JSON.stringify({ enabled: nextState })
    });
    if (res.ok && data.ok) {
      showToast(`Forgot Password Portal turned ${nextState ? 'ON' : 'OFF'}`);
      refreshOverview(false);
    }
  }

  async function updateTargetUrl() {
    const url = document.getElementById('targetUrlInput').value.trim();
    const { res, data } = await api('/api/soc/target', {
      method: 'POST',
      body: JSON.stringify({ url })
    });
    if (res.ok && data.ok) {
      showToast('1st Server Target updated');
      refreshOverview(false);
    } else {
      showToast(data.error || 'Invalid URL');
    }
  }

  async function blockIp() {
    const inp = document.getElementById('blockIpInput');
    const ip = inp.value.trim();
    if (!ip) return;
    const { res } = await api('/api/soc/controls/block-ip', {
      method: 'POST',
      body: JSON.stringify({ ip })
    });
    if (res.ok) {
      inp.value = '';
      showToast(`Blocked IP ${ip}`);
      refreshOverview(false);
    }
  }

  async function unblockIp(ip) {
    const { res } = await api('/api/soc/controls/unblock-ip', {
      method: 'POST',
      body: JSON.stringify({ ip })
    });
    if (res.ok) {
      showToast(`Unblocked IP ${ip}`);
      refreshOverview(false);
    }
  }

  async function unlockRateLimit(ip) {
    const { res, data } = await api('/api/soc/controls/unlock-rate-limit', {
      method: 'POST',
      body: JSON.stringify({ ip })
    });
    if (res.ok && data && !data.forwarded && latestData?.main_server?.url) {
      try {
        await fetch(`${latestData.main_server.url}/api/soc/unlock-ip`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ip })
        });
      } catch (e) {}
    }
    if (res.ok) {
      showToast(`Rate limit cleared for ${ip}`);
      refreshOverview(false);
    }
  }

  async function clearLogs() {
    const { res } = await api('/api/soc/logs/clear', { method: 'POST', body: '{}' });
    if (res.ok) {
      showToast('Security logs cleared');
      refreshOverview(false);
    }
  }

  function openAdminLoginModal() {
    const m = document.getElementById('adminLoginModal');
    const err = document.getElementById('saLoginErr');
    const pw = document.getElementById('saPw');
    if (err) err.textContent = '';
    if (pw) pw.value = '';
    if (m) m.style.display = 'flex';
    setTimeout(() => { if (pw) pw.focus(); }, 60);
  }

  function closeAdminLoginModal() {
    const m = document.getElementById('adminLoginModal');
    if (m) m.style.display = 'none';
  }

  function handleAdminNavClick() {
    if (socAdminToken) {
      openSuperAdminPanel();
    } else {
      openAdminLoginModal();
    }
  }

  function showSocMonitor() {
    const mainEl = document.getElementById('socMainView');
    const admEl = document.getElementById('socAdminView');
    if (mainEl) mainEl.style.display = 'grid';
    if (admEl) admEl.style.display = 'none';
    updateAdminNavButtons();
  }

  function lockSuperAdminPanel() {
    socAdminToken = '';
    adminData = null;
    sessionStorage.removeItem(ADMIN_TOKEN_KEY);
    showSocMonitor();
    showToast('Super Admin panel locked');
  }

  async function openSuperAdminPanel() {
    const mainEl = document.getElementById('socMainView');
    const admEl = document.getElementById('socAdminView');
    if (mainEl) mainEl.style.display = 'none';
    if (admEl) admEl.style.display = 'grid';
    updateAdminNavButtons();
    await loadSuperAdminState();
  }

  function refreshActiveView() {
    const admOpen = document.getElementById('socAdminView')?.style.display !== 'none';
    if (admOpen) {
      loadSuperAdminState(true);
    } else {
      refreshOverview(true);
    }
  }

  function switchAdminTab(tabName) {
    currentAdminTab = tabName;
    ['institutes', 'logo', 'settings'].forEach(t => {
      const panel = document.getElementById(`saTab_${t}`);
      const btn = document.getElementById(`saTabBtn_${t}`);
      if (panel) panel.style.display = t === tabName ? 'block' : 'none';
      if (btn) btn.classList.toggle('active', t === tabName);
    });
  }

  function renderAdminInstitutes() {
    const tbody = document.getElementById('saInstTableBody');
    const countEl = document.getElementById('saInstTotalCount');
    if (!tbody || !adminData) return;
    const allInsts = adminData.institutes || [];
    if (countEl) countEl.textContent = String(allInsts.length);
    const term = (document.getElementById('saInstSearch')?.value || '').trim().toLowerCase();
    const list = allInsts.filter(i => !term || i.name.toLowerCase().includes(term) || i.id.toLowerCase().includes(term) || (i.loc || '').toLowerCase().includes(term));

    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="muted-cell">No institutes registered yet.</td></tr>';
      return;
    }

    tbody.innerHTML = list.map(i => `
      <tr>
        <td><b>${esc(i.name)}</b></td>
        <td>${esc(i.loc || '-')}</td>
        <td><div style="font-size:12px">${esc(i.det || '-')}</div><div class="text-muted" style="font-size:11px">${esc(i.email || '')}</div></td>
        <td><span class="sa-id-pill">${esc(i.id)}</span></td>
        <td><span class="sa-pw-code">${esc(i.pw || '-')}</span></td>
        <td>
          <div class="sa-row-actions">
            <button type="button" class="btn-ghost" onclick="openResetPwModal('${esc(i.id)}')">🔑 Reset PW</button>
            <button type="button" class="btn-danger-sm" onclick="openDelInstModal('${esc(i.id)}')">Delete</button>
          </div>
        </td>
      </tr>
    `).join('');
  }

  function renderSuperAdminState() {
    if (!adminData) return;
    renderAdminInstitutes();

    const logoSrc = adminData.logo || 'igyr-logo.jpg';
    const headerLogo = document.getElementById('saHeaderLogo');
    const previewLogo = document.getElementById('saLogoPreview');
    if (headerLogo) headerLogo.src = logoSrc;
    if (previewLogo) previewLogo.src = logoSrc;

    const ss = adminData.site_settings || {};
    const abEl = document.getElementById('saSetAbout');
    const prEl = document.getElementById('saSetPrivacy');
    const poEl = document.getElementById('saSetPolicies');
    const igEl = document.getElementById('saSetIg');
    const fbEl = document.getElementById('saSetFb');
    const liEl = document.getElementById('saSetLi');
    if (abEl && document.activeElement !== abEl) abEl.value = ss.about_text || '';
    if (prEl && document.activeElement !== prEl) prEl.value = ss.privacy_text || '';
    if (poEl && document.activeElement !== poEl) poEl.value = ss.policies_text || '';
    if (igEl && document.activeElement !== igEl) igEl.value = ss.social_instagram || '';
    if (fbEl && document.activeElement !== fbEl) fbEl.value = ss.social_facebook || '';
    if (liEl && document.activeElement !== liEl) liEl.value = ss.social_linkedin || '';
  }

  async function loadSuperAdminState(manual = false) {
    try {
      const { res, data } = await api('/api/soc/admin/overview');
      if (res.ok && data.ok) {
        adminData = data;
        renderSuperAdminState();
        if (manual) showToast('Super Admin panel synchronized');
      }
    } catch (e) {
      if (manual) showToast('Admin sync notice: ' + e.message);
    }
  }

  async function saCreateInstitute() {
    const name = (document.getElementById('saInName')?.value || '').trim();
    const email = (document.getElementById('saInEmail')?.value || '').trim();
    const loc = (document.getElementById('saInLoc')?.value || '').trim();
    const det = (document.getElementById('saInDet')?.value || '').trim();
    if (!name) return showToast('Enter institute name');
    const btn = document.getElementById('saAddInstBtn');
    const banner = document.getElementById('saInstCreatedBanner');
    if (btn) btn.disabled = true;
    try {
      const { res, data } = await api('/api/soc/admin/institutes', {
        method: 'POST',
        body: JSON.stringify({ name, email, loc, det })
      });
      if (res.ok && data.ok && data.institute) {
        const ins = data.institute;
        ['saInName', 'saInEmail', 'saInLoc', 'saInDet'].forEach(id => {
          const el = document.getElementById(id);
          if (el) el.value = '';
        });
        if (banner) {
          banner.style.display = 'block';
          banner.innerHTML = `✅ Created <b>${esc(ins.name)}</b> • ID: <code>${esc(ins.id)}</code> • Password: <code>${esc(ins.pw)}</code>`;
        }
        showToast(`Institute "${ins.name}" created!`);
        await loadSuperAdminState();
        refreshOverview(false);
      } else {
        showToast(data.error || 'Failed to add institute');
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function randomPw6() {
    const chars = 'abcdefghijklmnopqrstuvwxyz0123456789';
    let out = '';
    for (let i = 0; i < 6; i++) out += chars[Math.floor(Math.random() * chars.length)];
    return out;
  }

  function openResetPwModal(instId) {
    pendingResetInstId = instId;
    const ins = (adminData?.institutes || []).find(i => i.id === instId);
    const desc = document.getElementById('saResetPwDesc');
    const inp = document.getElementById('saResetPwVal');
    if (desc) desc.innerHTML = `Set a new password for <b>${esc(ins ? ins.name : instId)}</b> (Login ID: <code>${esc(instId)}</code>)`;
    if (inp) inp.value = randomPw6();
    const m = document.getElementById('saResetPwModal');
    if (m) m.style.display = 'flex';
  }

  function closeResetPwModal() {
    const m = document.getElementById('saResetPwModal');
    if (m) m.style.display = 'none';
  }

  function saGenerateResetPw() {
    const inp = document.getElementById('saResetPwVal');
    if (inp) inp.value = randomPw6();
  }

  async function saConfirmResetPw() {
    const pw = (document.getElementById('saResetPwVal')?.value || '').trim();
    if (!pendingResetInstId || !pw) return showToast('Password cannot be empty');
    const { res, data } = await api('/api/soc/admin/institutes/reset-password', {
      method: 'POST',
      body: JSON.stringify({ id: pendingResetInstId, pw })
    });
    if (res.ok && data.ok) {
      closeResetPwModal();
      showToast(`Password for ${pendingResetInstId} updated to "${pw}"`);
      await loadSuperAdminState();
    } else {
      showToast(data.error || 'Password reset failed');
    }
  }

  function openDelInstModal(instId) {
    pendingDelInstId = instId;
    const ins = (adminData?.institutes || []).find(i => i.id === instId);
    const desc = document.getElementById('saDelInstDesc');
    if (desc) desc.innerHTML = `Permanently wipe <b>${esc(ins ? ins.name : instId)}</b> (<code>${esc(instId)}</code>) and ALL associated classes, faculty, students, attendance, fees, timetables, and exams?`;
    const m = document.getElementById('saConfirmDelModal');
    if (m) m.style.display = 'flex';
  }

  function closeDelInstModal() {
    const m = document.getElementById('saConfirmDelModal');
    if (m) m.style.display = 'none';
  }

  async function saConfirmDeleteInst() {
    if (!pendingDelInstId) return;
    const { res, data } = await api('/api/soc/admin/institutes/delete', {
      method: 'POST',
      body: JSON.stringify({ id: pendingDelInstId })
    });
    if (res.ok && data.ok) {
      closeDelInstModal();
      showToast(`Institute "${pendingDelInstId}" permanently deleted`);
      await loadSuperAdminState();
      refreshOverview(false);
    } else {
      showToast(data.error || 'Delete failed');
    }
  }

  function saUploadPublicLogo() {
    const fileEl = document.getElementById('saLogoFile');
    const file = fileEl && fileEl.files && fileEl.files[0];
    if (!file) return showToast('Select an image file first');
    const reader = new FileReader();
    reader.onload = async () => {
      const dataUrl = String(reader.result || '');
      const { res, data } = await api('/api/soc/admin/logo', {
        method: 'POST',
        body: JSON.stringify({ logo: dataUrl })
      });
      if (res.ok && data.ok) {
        showToast('Public Portal Logo saved to Turso!');
        await loadSuperAdminState();
      } else {
        showToast(data.error || 'Logo save failed');
      }
    };
    reader.readAsDataURL(file);
  }

  async function saResetDefaultLogo() {
    const { res, data } = await api('/api/soc/admin/logo', {
      method: 'POST',
      body: JSON.stringify({ logo: '' })
    });
    if (res.ok && data.ok) {
      showToast('Reverted to default IGYR logo');
      await loadSuperAdminState();
    } else {
      showToast(data.error || 'Reset failed');
    }
  }

  async function saSavePlatformSettings() {
    const payload = {
      about_text: (document.getElementById('saSetAbout')?.value || '').trim(),
      privacy_text: (document.getElementById('saSetPrivacy')?.value || '').trim(),
      policies_text: (document.getElementById('saSetPolicies')?.value || '').trim(),
      social_instagram: (document.getElementById('saSetIg')?.value || '').trim(),
      social_facebook: (document.getElementById('saSetFb')?.value || '').trim(),
      social_linkedin: (document.getElementById('saSetLi')?.value || '').trim()
    };
    const btn = document.getElementById('saSaveSettingsBtn');
    if (btn) btn.disabled = true;
    try {
      const { res, data } = await api('/api/soc/admin/settings', {
        method: 'POST',
        body: JSON.stringify(payload)
      });
      if (res.ok && data.ok) {
        showToast('Platform Settings & Footer Links saved!');
        await loadSuperAdminState();
      } else {
        showToast(data.error || 'Save settings failed');
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function submitAdminPortalLogin() {
    const uid = (document.getElementById('saUid').value || '').trim();
    const pw = (document.getElementById('saPw').value || '').trim();
    const err = document.getElementById('saLoginErr');
    const btn = document.getElementById('saSubmitBtn');
    if (!uid || !pw) {
      err.textContent = 'Enter Super Admin User ID and Password.';
      return;
    }
    err.textContent = '';
    btn.disabled = true;
    btn.textContent = 'Authenticating...';
    try {
      const { res, data } = await api('/api/soc/admin-login', {
        method: 'POST',
        body: JSON.stringify({ uid, pw })
      });
      if (res.ok && data.ok && data.admin_token) {
        document.getElementById('saPw').value = '';
        socAdminToken = data.admin_token;
        sessionStorage.setItem(ADMIN_TOKEN_KEY, socAdminToken);
        closeAdminLoginModal();
        showToast('Super Admin Panel unlocked inside SOC');
        await openSuperAdminPanel();
      } else {
        err.textContent = data.error || 'Invalid Super Admin User ID or Password.';
      }
    } catch (e) {
      err.textContent = 'Connection error: ' + e.message;
    } finally {
      btn.disabled = false;
      btn.textContent = 'Unlock Super Admin Panel \u2192';
    }
  }

  document.getElementById('socPw').addEventListener('keydown', e => {
    if (e.key === 'Enter') socLogin();
  });
  const saPwEl = document.getElementById('saPw');
  if (saPwEl) {
    saPwEl.addEventListener('keydown', e => {
      if (e.key === 'Enter') submitAdminPortalLogin();
    });
  }
  const maintMsgInpEl = document.getElementById('maintMsgInput');
  if (maintMsgInpEl) {
    maintMsgInpEl.addEventListener('input', () => { maintMsgDirty = true; });
  }

  window.socLogin = socLogin;
  window.socLogout = socLogout;
  window.refreshOverview = refreshOverview;
  window.toggleMaintenance = toggleMaintenance;
  window.saveMaintenanceMsg = saveMaintenanceMsg;
  window.syncMaintProgUI = syncMaintProgUI;
  window.saveMaintenanceProgress = saveMaintenanceProgress;
  window.setMaintenancePreset = setMaintenancePreset;
  window.toggleForgotPassword = toggleForgotPassword;
  window.updateTargetUrl = updateTargetUrl;
  window.blockIp = blockIp;
  window.unblockIp = unblockIp;
  window.unlockRateLimit = unlockRateLimit;
  window.clearLogs = clearLogs;
  window.openAdminLoginModal = openAdminLoginModal;
  window.closeAdminLoginModal = closeAdminLoginModal;
  window.submitAdminPortalLogin = submitAdminPortalLogin;
  window.handleAdminNavClick = handleAdminNavClick;
  window.showSocMonitor = showSocMonitor;
  window.lockSuperAdminPanel = lockSuperAdminPanel;
  window.refreshActiveView = refreshActiveView;
  window.switchAdminTab = switchAdminTab;
  window.renderAdminInstitutes = renderAdminInstitutes;
  window.saCreateInstitute = saCreateInstitute;
  window.openResetPwModal = openResetPwModal;
  window.closeResetPwModal = closeResetPwModal;
  window.saGenerateResetPw = saGenerateResetPw;
  window.saConfirmResetPw = saConfirmResetPw;
  window.openDelInstModal = openDelInstModal;
  window.closeDelInstModal = closeDelInstModal;
  window.saConfirmDeleteInst = saConfirmDeleteInst;
  window.saUploadPublicLogo = saUploadPublicLogo;
  window.saResetDefaultLogo = saResetDefaultLogo;
  window.saSavePlatformSettings = saSavePlatformSettings;
  window.renderInstituteTable = renderInstituteTable;
  window.toggleSocTheme = toggleSocTheme;

  if (socToken) showApp();
  else showLogin();
})();
