/**
 * Shared Meeting History Manager used by /history, /ai-recorded, /uploaded-history.
 */
window.initHistoryPage = function ({ defaultSource = '', heading = 'Meeting History' } = {}) {
  let currentMeetings = [];
  let activeMeetingId = null;
  let activeSummaryText = '';
  let activeTranscriptText = '';
  let activeSource = defaultSource;
  let searchTimer = null;
  let detailModal = null;

  const esc = AC.escHtml;

  async function loadMeetings() {
    const q = (document.getElementById('historySearch')?.value || '').trim();
    const params = new URLSearchParams();
    if (activeSource) params.set('source', activeSource);
    if (q) params.set('q', q);

    const tbody = document.getElementById('meetingTableBody');
    try {
      const res = await fetch('/api/history?' + params.toString());
      const data = await res.json();
      currentMeetings = data.meetings || [];
      const countEl = document.getElementById('meetingCount');
      if (countEl) countEl.textContent = currentMeetings.length;

      if (!currentMeetings.length) {
        tbody.innerHTML =
          '<tr><td colspan="7" class="text-center text-muted py-4">No meetings found yet. Start a live meeting or upload an audio recording!</td></tr>';
        return;
      }

      tbody.innerHTML = currentMeetings
        .map((m, i) => {
          const srcBadge =
            m.source === 'live'
              ? '<span class="badge text-bg-primary">🎤 Live</span>'
              : '<span class="badge text-bg-success">📁 Upload</span>';
          const statusBadge =
            m.status === 'active'
              ? '<span class="badge text-bg-warning ms-1">Draft</span>'
              : '';
          const actionsBadge = `${m.actions_done ?? 0}/${m.actions_count ?? 0}`;
          return `
            <tr>
              <td class="text-muted small">${i + 1}</td>
              <td>
                <div class="fw-semibold">${esc(m.title)} ${statusBadge}</div>
                <div class="small text-muted">${(m.word_count ?? 0).toLocaleString()} words</div>
              </td>
              <td>${srcBadge}</td>
              <td class="small">${esc(AC.formatDate(m.created_at))}</td>
              <td class="small">${esc(m.duration || '—')}</td>
              <td class="small"><span class="badge bg-light text-dark border">${actionsBadge}</span></td>
              <td class="text-end text-nowrap">
                <button class="btn btn-sm btn-primary me-1" data-view="${m.id}">View</button>
                <button class="btn btn-sm btn-outline-secondary me-1" data-rename="${m.id}" title="Rename">✏️</button>
                <button class="btn btn-sm btn-outline-danger" data-delete="${m.id}" title="Delete">🗑</button>
              </td>
            </tr>`;
        })
        .join('');

      tbody.querySelectorAll('[data-view]').forEach((btn) =>
        btn.addEventListener('click', () => viewMeeting(Number(btn.dataset.view)))
      );
      tbody.querySelectorAll('[data-rename]').forEach((btn) =>
        btn.addEventListener('click', () => renameMeeting(Number(btn.dataset.rename)))
      );
      tbody.querySelectorAll('[data-delete]').forEach((btn) =>
        btn.addEventListener('click', () => deleteMeeting(Number(btn.dataset.delete)))
      );
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="7" class="text-center text-danger py-4">Failed to load history: ${esc(err.message)}</td></tr>`;
    }
  }

  async function viewMeeting(id) {
    activeMeetingId = id;
    AC.stopSpeaking();
    // Reset to Transcript tab
    document.querySelectorAll('[data-mtab]').forEach((b) => b.classList.remove('active'));
    document.querySelectorAll('[id^="mtab-"]').forEach((p) => p.classList.add('d-none'));
    document.querySelector('[data-mtab="transcript"]')?.classList.add('active');
    document.getElementById('mtab-transcript')?.classList.remove('d-none');

    document.getElementById('modalTitle').textContent = 'Loading…';
    document.getElementById('modalTranscript').textContent = 'Loading…';
    document.getElementById('modalSummary').textContent = '';
    document.getElementById('modalActions').innerHTML = '';
    document.getElementById('modalKeywords').innerHTML = '';
    document.getElementById('modalLogs').innerHTML = '';
    document.getElementById('modalAudioWrap').classList.add('d-none');

    if (!detailModal) {
      detailModal = new bootstrap.Modal(document.getElementById('detailModal'));
    }
    detailModal.show();

    const res = await fetch('/api/meeting/' + id);
    const data = await res.json();
    if (!res.ok) {
      document.getElementById('modalTitle').textContent = 'Error';
      document.getElementById('modalTranscript').textContent = data.error || 'Could not load meeting.';
      return;
    }

    const m = data.meeting;
    activeSummaryText = m.summary || '';
    activeTranscriptText = m.transcript || '';

    document.getElementById('modalTitle').textContent = m.title;
    document.getElementById('modalMeta').textContent =
      `${m.source === 'live' ? 'Live Meeting' : 'Uploaded Audio'} · ${AC.formatDate(m.created_at)} · Duration: ${m.duration || '—'} · ${m.word_count || 0} words`;
    document.getElementById('modalTranscript').textContent = m.transcript || '(empty)';
    document.getElementById('modalSummary').textContent = m.summary || 'Summary not available.';

    // Export links
    document.getElementById('exportTxtBtn').href = `/api/meeting/${id}/export?format=txt`;
    document.getElementById('exportMdBtn').href = `/api/meeting/${id}/export?format=md`;
    document.getElementById('exportJsonBtn').href = `/api/meeting/${id}/export?format=json`;

    // Audio player if uploaded file exists
    if (m.audio_url) {
      document.getElementById('modalAudioWrap').classList.remove('d-none');
      document.getElementById('modalAudioPlayer').src = m.audio_url;
    } else {
      document.getElementById('modalAudioPlayer').removeAttribute('src');
    }

    // Actions
    renderModalActions(data.actions || []);

    // Keywords
    const kwWrap = document.getElementById('modalKeywords');
    const hits = data.keyword_hits || [];
    const fallbackObj = m.keywords || {};
    if (hits.length) {
      kwWrap.innerHTML = hits
        .map((h) => `<span class="badge text-bg-info me-2 mb-2 fs-6">${esc(h.keyword)} ×${h.count}</span>`)
        .join('');
    } else if (Object.keys(fallbackObj).length) {
      kwWrap.innerHTML = Object.entries(fallbackObj)
        .map(([k, v]) => `<span class="badge text-bg-info me-2 mb-2 fs-6">${esc(k)} ×${v}</span>`)
        .join('');
    } else {
      kwWrap.innerHTML = '<p class="text-muted mb-0">No trigger keywords detected in this meeting.</p>';
    }

    // Logs
    const logsWrap = document.getElementById('modalLogs');
    const logs = data.logs || [];
    if (logs.length) {
      logsWrap.innerHTML = logs
        .map(
          (l) => `
        <div class="small border-bottom py-2 d-flex gap-2 align-items-start">
          <span class="badge ${levelBadge(l.level)}">${esc(l.level)}</span>
          <div class="flex-grow-1">
            <div>${esc(l.message)}</div>
            <div class="text-muted">${esc(AC.formatDate(l.created_at))} · ${esc(l.event_type)}</div>
          </div>
        </div>`
        )
        .join('');
    } else {
      logsWrap.innerHTML = '<p class="text-muted mb-0">No log entries recorded for this meeting.</p>';
    }
  }

  function levelBadge(level) {
    if (level === 'success') return 'text-bg-success';
    if (level === 'warning') return 'text-bg-warning';
    if (level === 'error') return 'text-bg-danger';
    return 'text-bg-secondary';
  }

  function renderModalActions(actions) {
    const actDiv = document.getElementById('modalActions');
    if (!actions.length) {
      actDiv.innerHTML = '<p class="text-muted small mb-2">No action items captured yet. Add one below!</p>';
      return;
    }
    actDiv.innerHTML = actions
      .map(
        (a) => `
      <div class="ac-action-row ${a.status === 'done' ? 'done' : ''}">
        <input class="form-check-input mt-1" type="checkbox" ${a.status === 'done' ? 'checked' : ''} data-toggle-action="${a.id}" />
        <div class="flex-grow-1">
          <div class="fw-semibold ac-action-text">${esc(a.task)}</div>
          <div class="d-flex gap-2 flex-wrap mt-1">
            <span class="badge text-bg-primary">👤 ${esc(a.owner || 'Team')}</span>
            ${a.due_date ? `<span class="badge text-bg-warning">📅 ${esc(a.due_date)}</span>` : ''}
            <span class="badge ${a.status === 'done' ? 'text-bg-success' : 'text-bg-secondary'}">${esc(a.status)}</span>
          </div>
        </div>
        <button class="btn btn-sm btn-outline-danger" data-del-action="${a.id}" title="Remove">×</button>
      </div>`
      )
      .join('');

    actDiv.querySelectorAll('[data-toggle-action]').forEach((cb) => {
      cb.addEventListener('change', async () => {
        const aid = Number(cb.dataset.toggleAction);
        const nextStatus = cb.checked ? 'done' : 'pending';
        const res = await fetch('/api/action/' + aid, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ status: nextStatus }),
        });
        if (res.ok) {
          AC.showToast(`Marked as ${nextStatus}`, 'success');
          viewMeeting(activeMeetingId);
          loadMeetings();
        }
      });
    });

    actDiv.querySelectorAll('[data-del-action]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const aid = Number(btn.dataset.delAction);
        const res = await fetch('/api/action/' + aid, { method: 'DELETE' });
        if (res.ok) {
          viewMeeting(activeMeetingId);
          loadMeetings();
        }
      });
    });
  }

  async function renameMeeting(id) {
    const m = currentMeetings.find((x) => x.id === id);
    const nextTitle = prompt('Enter new meeting title:', m ? m.title : '');
    if (!nextTitle || !nextTitle.trim()) return;
    const res = await fetch('/api/meeting/' + id, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: nextTitle.trim() }),
    });
    const data = await res.json();
    if (!res.ok) return AC.showToast(data.error || 'Rename failed', 'danger');
    AC.showToast('Meeting renamed!', 'success');
    loadMeetings();
  }

  async function deleteMeeting(id) {
    const m = currentMeetings.find((x) => x.id === id);
    if (!confirm(`Delete "${m ? m.title : 'this meeting'}"? This cannot be undone.`)) return;
    const res = await fetch('/api/meeting/' + id, { method: 'DELETE' });
    const data = await res.json();
    if (!res.ok) return AC.showToast(data.error || 'Delete failed', 'danger');
    AC.showToast('Meeting deleted', 'warning');
    loadMeetings();
  }

  // Modal tab wiring
  document.querySelectorAll('[data-mtab]').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('[data-mtab]').forEach((b) => b.classList.remove('active'));
      document.querySelectorAll('[id^="mtab-"]').forEach((p) => p.classList.add('d-none'));
      btn.classList.add('active');
      document.getElementById('mtab-' + btn.dataset.mtab)?.classList.remove('d-none');
    });
  });

  // Add manual action item
  document.getElementById('addActionForm')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!activeMeetingId) return;
    const task = document.getElementById('newActionTask').value.trim();
    const owner = document.getElementById('newActionOwner').value.trim() || 'Team';
    const due_date = document.getElementById('newActionDue').value.trim();
    if (!task) return;
    const res = await fetch(`/api/meeting/${activeMeetingId}/actions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ task, owner, due_date }),
    });
    if (res.ok) {
      document.getElementById('addActionForm').reset();
      AC.showToast('Action item added!', 'success');
      viewMeeting(activeMeetingId);
      loadMeetings();
    }
  });

  // TTS buttons
  document.getElementById('ttsSummaryBtn')?.addEventListener('click', () => AC.speakText(activeSummaryText));
  document.getElementById('ttsTranscriptBtn')?.addEventListener('click', () => AC.speakText(activeTranscriptText));
  document.getElementById('ttsStopBtn')?.addEventListener('click', () => AC.stopSpeaking());

  document.getElementById('detailModal')?.addEventListener('hidden.bs.modal', () => {
    AC.stopSpeaking();
    const player = document.getElementById('modalAudioPlayer');
    if (player) player.pause();
  });

  // Search debounce
  document.getElementById('historySearch')?.addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadMeetings, 250);
  });

  // Source filter buttons
  document.querySelectorAll('[data-source-filter]').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('[data-source-filter]').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      activeSource = btn.dataset.sourceFilter;
      loadMeetings();
    });
  });

  loadMeetings();
};
