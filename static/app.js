/**
 * Shared frontend helpers for AutoClone AI.
 */

window.AC = (function () {
  let currentAudio = null;

  function escHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatDate(str) {
    if (!str) return '—';
    return String(str).replace('T', ' ').slice(0, 16);
  }

  function showToast(message, type = 'info') {
    let container = document.getElementById('acToastContainer');
    if (!container) {
      container = document.createElement('div');
      container.id = 'acToastContainer';
      document.body.appendChild(container);
    }
    const el = document.createElement('div');
    el.className = `ac-toast ${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transition = 'opacity 0.25s';
      setTimeout(() => el.remove(), 260);
    }, 3200);
  }

  function renderNavbar(activePath) {
    const mount = document.getElementById('acNavbarMount');
    if (!mount) return;
    const links = [
      { href: '/', label: 'Home' },
      { href: '/auto-join', label: 'Live Meeting' },
      { href: '/upload', label: 'Upload Audio' },
      { href: '/history', label: 'History' },
      { href: '/keywords', label: 'Keywords' },
      { href: '/analytics', label: 'Analytics & Logs' },
    ];
    const linksHtml = links
      .map(
        (l) =>
          `<li class="nav-item"><a class="nav-link ${activePath === l.href ? 'active' : ''}" href="${l.href}">${l.label}</a></li>`
      )
      .join('');

    mount.innerHTML = `
      <nav class="navbar navbar-expand-lg ac-navbar">
        <div class="container">
          <a class="navbar-brand d-flex align-items-center gap-2" href="/">
            <img src="/static/logo.png" alt="Logo" style="height:28px;border-radius:4px;background:#fff;padding:2px;">
            <span>AutoClone AI</span>
          </a>
          <button class="navbar-toggler border-light" type="button" data-bs-toggle="collapse" data-bs-target="#acMainNav" aria-controls="acMainNav" aria-expanded="false" aria-label="Toggle navigation">
            <span class="navbar-toggler-icon" style="filter:invert(1);"></span>
          </button>
          <div class="collapse navbar-collapse" id="acMainNav">
            <ul class="navbar-nav me-auto mb-2 mb-lg-0 ms-lg-3">${linksHtml}</ul>
            <ul class="navbar-nav align-items-lg-center gap-1" id="acAuthNav">
              <li class="nav-item"><a class="nav-link" href="/login">Login</a></li>
              <li class="nav-item"><a class="btn btn-sm btn-light fw-semibold ms-lg-1" href="/signup">Sign Up</a></li>
            </ul>
          </div>
        </div>
      </nav>`;

    // Hydrate auth + DB badge
    fetch('/api/me')
      .then((r) => r.json())
      .then((data) => {
        const authUl = document.getElementById('acAuthNav');
        if (!authUl) return;
        const dbBadge =
          data.db_engine === 'postgresql'
            ? `<span class="ac-db-badge ac-db-pg me-lg-2">Supabase PG</span>`
            : `<span class="ac-db-badge ac-db-sqlite me-lg-2">SQLite</span>`;
        if (data.logged_in) {
          authUl.innerHTML = `
            <li class="nav-item d-flex align-items-center">${dbBadge}</li>
            <li class="nav-item"><span class="nav-link fw-semibold">👤 ${escHtml(data.username)}</span></li>
            <li class="nav-item"><button class="btn btn-sm btn-outline-light ms-lg-1" id="acLogoutBtn">Logout</button></li>`;
          document.getElementById('acLogoutBtn')?.addEventListener('click', async () => {
            await fetch('/api/logout', { method: 'POST' });
            showToast('Logged out successfully.', 'success');
            setTimeout(() => location.reload(), 400);
          });
        } else {
          authUl.innerHTML = `
            <li class="nav-item d-flex align-items-center">${dbBadge}</li>
            <li class="nav-item"><a class="nav-link" href="/login">Login</a></li>
            <li class="nav-item"><a class="btn btn-sm btn-light fw-semibold ms-lg-1" href="/signup">Sign Up</a></li>`;
        }
      })
      .catch(() => {});
  }

  function stopSpeaking() {
    try {
      window.speechSynthesis?.cancel();
    } catch (_) {}
    if (currentAudio) {
      try {
        currentAudio.pause();
        currentAudio.currentTime = 0;
      } catch (_) {}
      currentAudio = null;
    }
  }

  async function speakText(text, { lang = 'en', preferServer = false, voice = null, rate = 0.98 } = {}) {
    const clean = String(text || '').trim();
    if (!clean) return;
    stopSpeaking();

    if (!preferServer && 'speechSynthesis' in window) {
      try {
        const utt = new SpeechSynthesisUtterance(clean.slice(0, 2200));
        utt.lang = lang;
        utt.rate = rate;
        if (voice) utt.voice = voice;
        window.speechSynthesis.speak(utt);
        return;
      } catch (_) {}
    }

    // Reliable server-side gTTS MP3 fallback
    try {
      const res = await fetch('/api/tts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: clean.slice(0, 2200), lang }),
      });
      if (!res.ok) throw new Error('TTS failed');
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      currentAudio = new Audio(url);
      currentAudio.onended = () => URL.revokeObjectURL(url);
      await currentAudio.play();
    } catch (e) {
      showToast('Voice playback unavailable: ' + e.message, 'warning');
    }
  }

  return { escHtml, formatDate, showToast, renderNavbar, speakText, stopSpeaking };
})();
