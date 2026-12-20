/* GSIE Spatial. QGIS owns all drafts, history, credentials and pending operations. */
(() => {
  'use strict';
  const $ = sel => document.querySelector(sel);
  const esc = value => String(value == null ? '' : value).replace(/[&<>"']/g,
    ch => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'})[ch]);
  const uid = () => 'g' + Array.from(crypto.getRandomValues(new Uint8Array(16)),
    n => n.toString(16).padStart(2, '0')).join('');
  const token = $('meta[name=qgisia-bridge-token]').content;
  const input = $('#prompt'), log = $('#conversation'), dialog = $('#dialog');
  const view = new URLSearchParams(location.search).get('view') === 'atlas' ? 'atlas' : 'aurore';
  document.body.dataset.view = view;
  document.querySelectorAll('button[data-view]').forEach(b => {
    b.disabled = b.dataset.view === view;
    b.setAttribute('aria-pressed', String(b.disabled));
  });
  let state, dirty = false, writing = false, polling = false, online = false;
  let revision = 0, backup = '', timer, toastTimer, lastRender = '', layers = [], modalId = 0;
  const chat = () => state && state.conversations.find(c => c.id === state.active);
  const latest = c => c && c.turns[c.turns.length - 1];
  const running = () => state && state.conversations.some(c => latest(c) && !latest(c).result);
  function notice(message) {
    const target = dialog.open ? $('#modal .message') : $('#toast');
    target.textContent = message;
    target.hidden = false;
    if (!dialog.open) {
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => { target.hidden = true; }, 4800);
    }
  }
  async function request(path, data) {
    const headers = {'X-QGISIA-Token': token};
    if (data) headers['Content-Type'] = 'application/json';
    const resp = await fetch('/api/' + path, {headers, method: data ? 'POST' : 'GET',
      body: data ? JSON.stringify(data) : undefined, credentials:'omit', cache:'no-store', redirect:'error'});
    const payload = await resp.json();
    if (!resp.ok || payload.ok === false) {
      const error = new Error(payload.error || payload.message || 'QGIS ne répond pas.');
      error.status = resp.status;
      throw error;
    }
    return payload;
  }
  function controls() {
    input.disabled = !state;
    $('#send').disabled = !online || writing || running() || !input.value.trim();
    document.querySelectorAll('[data-option]').forEach(b => b.disabled = writing || !online || running());
    $('#where').classList.toggle('off', !online);
    $('#where span').textContent = !online ? 'Connexion à QGIS…' :
      writing || dirty ? 'Synchronisation…' : 'QGIS · Synchronisé';
    $('#recover').hidden = !backup;
  }
  function resize() {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 142) + 'px';
    controls();
  }
  // Only render the two-column table and headings in a local delivery note.
  // All other text, including names coming from QGIS, stays inert.
  function reportPreview(markdown) {
    return markdown.split('\n').map(line => {
      const row = /^\|([^|]+)\|([^|]+)\|$/.exec(line);
      if (row && /^[-: ]+$/.test(row[1])) return '';
      if (row) return '<div class="metric"><span>' + esc(row[1]) + '</span><b>' + esc(row[2]) + '</b></div>';
      if (/^#{1,2} /.test(line)) return '<h4>' + esc(line.replace(/^#+ /, '')) + '</h4>';
      return line ? '<div>' + esc(line) + '</div>' : '';
    }).join('');
  }
  function transcript(c) {
    const turns = c ? c.turns : [];
    const key = JSON.stringify([state.epoch, state.active, turns]);
    if (lastRender === key) return;
    lastRender = key;
    document.body.classList.toggle('working', !!turns.length);
    log.hidden = !turns.length;
    log.innerHTML = turns.map(({query, result:r}, i) => {
      let answer = '<div class="state"><span class="loading"></span>Traitement en cours…</div>';
      if (r) {
        const content = r.content || r.answer || r.message || r.text || r.final_answer || r.error || r.summary || '';
        const summary = r.report_markdown ? esc(content).replace(' Nouvelle version. ',
          '<br><br><b>Nouvelle version.</b> ') : esc(content);
        answer = (r.report_markdown ? '<h3>Bilan de livraison</h3>' : '') +
          '<div class="copytext">' + summary + '</div>';
        if (r.paused && r.question && !content.includes(r.question))
          answer += '<p><b>' + esc(r.question) + '</b></p>';
        if (r.paused && i === turns.length - 1)
          answer += '<div class="actions">' + r.options.map((o, n) =>
            '<button class="sub" data-option="' + n + '">' + esc(o) + '</button>').join('') + '</div>';
        if (r.report_markdown) answer += '<details><summary>Consulter le bilan</summary><div class="note-preview">' +
          reportPreview(r.report_markdown) + '</div></details><div class="actions"><button class="sub" data-report="' +
          i + '">' + icon('note') + 'Télécharger le bilan</button></div>';
        if (r.status === 'needs_input' && !r.paused && state.model.mode === 'tools')
          answer += '<button class="sub" data-act="connect">Choisir un modèle</button>';
        const engine = r.engine === 'api' || r.engine === 'ollama' ? r.model : 'Outils QGIS';
        answer += '<div class="foot">' + esc(engine) +
          (r.status === 'failed' ? ' · Échec' : r.status === 'review' ? ' · À vérifier' : r.status === 'partial' ? ' · Résultat partiel' : '') + '</div>';
      }
      return '<div class="turn user"><div class="bubble">' + esc(query) +
        '</div></div><div class="turn bot"><img src="marque.svg" alt="GSIE Spatial"><div class="bubble">' +
        answer + '</div></div>';
    }).join('');
    log.scrollTop = log.scrollHeight;
    if (latest(c) && latest(c).result) refreshLayers().catch(() => {});
  }
  function accept(next, ownRevision) {
    if (state && next.version < state.version) return;
    online = true;
    if (!next.conversations) return controls();
    const reset = state && state.epoch !== next.epoch;
    const prev = chat(), old = state;
    state = next;
    const c = chat();
    const draft = c ? c.draft : '';
    if (reset) {
      backup = ''; dirty = false; layers = [];
      dialog.close(); clearTimeout(timer);
      notice('Projet changé. Une nouvelle session commence.');
      refreshLayers().catch(() => {});
    } else if (ownRevision === revision) {
      dirty = false;
    } else if (dirty && ownRevision === undefined && old &&
        (old.active !== state.active || (prev && prev.draft !== draft))) {
      if (input.value !== draft) backup = input.value;
      dirty = false;
    }
    if (!dirty && input.value !== draft) input.value = draft;
    $('#model-name').textContent = state.model.label;
    $('#engine').innerHTML = icon(state.model.mode === 'api' ? 'cloud' : 'cpu') +
      ({tools:'Configurer l’IA', ollama:'IA locale', api:'API distante'})[state.model.mode];
    $('footer').dataset.remote = String(state.model.mode === 'api');
    $('#privacy').textContent = state.model.mode === 'api' ? 'Traitement distant' : 'Session locale';
    transcript(c);
    resize();
  }
  async function poll() {
    if (polling || writing) return;
    polling = true;
    try {
      const next = await request('spatial/state' + (state ? '?since=' + state.version : ''));
      if (!writing) accept(next);
    } catch (_) {
      online = false;
      controls();
    } finally { polling = false; }
  }
  let pending = Promise.resolve();
  function write(operation) {
    const job = async () => {
      if (!state) return notice('Attendez la connexion à QGIS.');
      writing = true; controls();
      try {
        await operation();
      } catch (e) {
        if (e.status === 409 && dirty) { backup = input.value; dirty = false; }
        if (!e.status) online = false;
        notice(e.status ? e.message : 'Liaison interrompue. Vérifiez le résultat dans QGIS avant de réessayer.');
      } finally {
        writing = false; controls();
        await poll();
      }
    };
    return pending = pending.then(job, job);
  }
  async function session(action, payload, rev) {
    const data = Object.assign({action, id:state.active || uid(), version:state.version}, payload);
    accept(await request('spatial/session', data), rev);
  }
  async function saveDraft() {
    clearTimeout(timer);
    if (dirty) await session('draft', {draft:input.value}, revision);
  }
  function edited() {
    dirty = true; revision++; resize();
    clearTimeout(timer);
    timer = setTimeout(() => write(saveDraft), 250);
  }
  function start(query) {
    if (!query.trim() || !state) return;
    if (writing || running()) return notice('Attendez la fin de la synchronisation ou du traitement.');
    const rev = revision;
    const id = state.active, epoch = state.epoch;
    clearTimeout(timer);
    write(async () => {
      if (state.epoch !== epoch || state.active !== id) return notice('Vérifiez la discussion active.');
      await session('start', {query:query.trim(), request_id:uid()}, rev);
      dialog.close();
      input.focus();
    });
  }
  input.addEventListener('input', edited);
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      if (!$('#send').disabled) start(input.value);
    }
  });
  $('#composer').onsubmit = e => { e.preventDefault(); start(input.value); };
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && dirty) write(saveDraft);
    else if (!document.hidden) poll();
  });
  function modal(title, content) {
    modalId++;
    $('#modal').innerHTML = '<div class="dialog-top"><h2 id="modal-title">' + esc(title) +
      '</h2><button class="ic" data-act="close" aria-label="Fermer">' + icon('close') +
      '</button></div>' + content + '<div class="message" role="status" hidden></div>';
    if (!dialog.open) dialog.showModal();
    return modalId;
  }
  dialog.onclose = () => { if (!dialog.open) { modalId++; $('#modal').textContent = ''; } };
  dialog.onclick = e => { if (e.target === dialog) dialog.close(); };
  const pick = (id, items, selected) => '<div class="pick"><select id="' + id + '">' +
    items.map(([k, v]) => '<option value="' + esc(k) + '"' + (k === selected ? ' selected' : '') +
    '>' + esc(v) + '</option>').join('') + '</select>' + icon('down') + '</div>';
  const primary = (act, label) => '<button class="full primary" data-act="' + act + '">' + esc(label) + '</button>';

  async function refreshLayers() {
    const epoch = state && state.epoch;
    const {result} = await request('qgis/getLayerReferences');
    if (!state || epoch !== state.epoch) return;
    layers = result.slice().sort((a,b) => a.name.localeCompare(b.name, 'fr', {numeric:true}));
    $('#context-name').textContent = layers.length + (layers.length > 1 ? ' couches' : ' couche');
  }
  async function openLayers(kind) {
    const titles = {compare:'Comparer deux versions', check:'Contrôler une couche', buffer:'Créer un tampon',
      layers:'Couches du projet', add:'Actions sur les couches'};
    const version = modal(titles[kind], '<p>Lecture du projet…</p>');
    await refreshLayers();
    if (version !== modalId || !dialog.open) return;
    const rows = layers.slice();
    if (kind === 'add') {
      modal(titles.add, '<div class="choices">' + ['layers','check','compare','buffer'].map(k =>
        '<button class="choose" data-ask="' + k + '">' + icon(k) + '<span>' +
        titles[k] + '</span></button>').join('') + '</div>');
      return;
    }
    if (kind === 'layers') {
      modal(titles.layers, (rows.length ? '<p>Insérez le nom d’une couche dans votre message.</p>' :
        '<p>Ajoutez une couche dans QGIS pour commencer.</p>') + '<div class="choices">' + rows.map((l,i) =>
        '<button class="choose" data-insert="' + i + '">' + icon('layers') + '<span><b>' + esc(l.name) +
        '</b><small>' + esc([l.geometryType || l.type, l.crs, l.featureCount >= 0 ? l.featureCount +
        ' entités' : ''].filter(Boolean).join(' · ')) + '</small></span></button>').join('') +
        '</div>' + primary('catalog', 'Lister les couches dans le chat'));
      document.querySelectorAll('[data-insert]').forEach(b => b.onclick = () => {
        input.setRangeText(rows[Number(b.dataset.insert)].name, input.selectionStart, input.selectionEnd, 'end');
        dialog.close(); edited(); input.focus();
      });
      return;
    }
    const items = rows.filter(l => l.type === 'vector').map(l => [l.id, l.name]);
    if (items.length < (kind === 'compare' ? 2 : 1)) {
      modal(titles[kind], '<p>Ajoutez ' + (kind === 'compare' ? 'deux couches vectorielles' :
        'une couche vectorielle') + ' dans QGIS pour utiliser cet outil.</p>' + primary('layers','Voir le projet'));
      return;
    }
    modal(titles[kind], '<label for="source">' + (kind === 'compare' ? 'Version initiale' : 'Couche source') +
      '</label>' + pick('source', items, items[0][0]) + (kind === 'compare' ?
      '<label for="target">Nouvelle version</label>' + pick('target', items, items[1][0]) +
      '<label for="field">Identifiant commun, facultatif</label><input id="field" placeholder="Par exemple ref">' +
      '<p class="muted">Laissez ce champ vide pour choisir parmi les champs proposés par QGIS.</p>' :
      kind === 'buffer' ? '<label for="distance">Distance en mètres</label>' +
      '<input id="distance" type="number" step="any" min="0.01" value="25">' +
      '<p class="muted">Le résultat sera ajouté comme couche temporaire. La source reste intacte.</p>' :
      '<p class="muted">Examine les géométries, les valeurs manquantes et la projection.</p>') +
      primary('run-tool', kind === 'buffer' ? 'Créer la couche temporaire' : kind === 'compare' ? 'Comparer les versions' : 'Lancer le contrôle'));
    $('[data-act="run-tool"]').onclick = () => {
      const source = rows.find(l => l.id === $('#source').value);
      let query = 'Contrôle la couche ' + source.name;
      if (kind === 'compare') {
        const target = rows.find(l => l.id === $('#target').value), field = $('#field').value.trim();
        if (source.id === target.id) return notice('Choisissez deux couches différentes.');
        query = 'Prépare le bilan de livraison de ' + source.name + ' vers ' + target.name +
          (field ? ' par ' + field : '');
      }
      if (kind === 'buffer') {
        const meters = Number($('#distance').value);
        if (!Number.isFinite(meters) || meters < 0.01 || meters > 1000000)
          return notice('Indiquez une distance entre 0,01 et 1 000 000 m.');
        query = 'Crée un tampon de ' + meters + ' m autour de ' + source.name;
      }
      if (running()) return notice('Attendez la fin du traitement en cours.');
      if (input.value.trim() && input.value.trim() !== query) backup = input.value;
      start(query);
    };
  }
  function history() {
    const rows = state.conversations.slice().reverse();
    modal('Discussions', '<p>Partagées entre Aurore et Atlas pendant cette session du projet.</p>' +
      rows.map(c => '<div class="row"><button class="disc" aria-current="' + (state.active === c.id) +
      '" data-select="' + esc(c.id) + '">' + esc(c.turns.length ? c.turns[0].query : c.draft || 'Nouvelle discussion') +
      '</button><button class="ic" aria-label="Supprimer" data-remove="' + esc(c.id) + '">' + icon('trash') +
      '</button></div>').join('') + primary('new', 'Nouvelle discussion'));
  }
  async function settings(mode) {
    const current = state.model;
    mode = mode || current.mode;
    const modes = {tools:['layers','QGIS'], ollama:['cpu','Ollama'], api:['cloud','API']};
    const id = modal('Choisir un moteur', '<div class="segment">' + Object.keys(modes).map(k =>
      '<button data-mode="' + k + '" aria-pressed="' + (mode === k) + '">' + icon(modes[k][0]) + modes[k][1] +
      '</button>').join('') + '</div><div id="options"><p>Chargement…</p></div>' +
      '<small>Ce choix s’applique aux deux vues. Un changement de moteur conserve la discussion à l’écran et démarre un nouveau contexte pour l’IA.</small>');
    let options = '';
    if (mode === 'tools') {
      options = '<p>Contrôlez vos données, comparez deux versions ou créez un tampon dans QGIS. Aucun modèle et aucune clé nécessaires.</p>';
    } else if (mode === 'ollama') {
      const {models} = await request('spatial/ollama');
      if (!models.length) throw new Error('Installez un modèle local dans Ollama puis réessayez.');
      options = '<label for="llm">Modèle local</label>' + pick('llm', models.map(m => [m,m]), current.name) +
        '<p>Ollama sur cet ordinateur · 127.0.0.1:11434. Choisissez un modèle capable d’utiliser des outils.</p>';
    } else {
      const {providers} = await request('spatial/providers');
      const provider = current.provider || 'openai';
      options = '<label for="provider">Fournisseur</label>' +
        pick('provider', Object.keys(providers).map(k => [k, providers[k].label]), provider) +
        '<label for="llm">Identifiant du modèle</label><input id="llm" autocomplete="off" value="' +
        esc(current.provider ? current.name : providers[provider].default) + '">' +
        '<label for="secret">Clé API temporaire</label><input id="secret" type="password" autocomplete="new-password" spellcheck="false">' +
        '<label class="both"><input id="consent" type="checkbox">J’accepte l’envoi au fournisseur des prochaines demandes, de leur contexte et des métadonnées et statistiques consultées. Des frais peuvent s’appliquer.</label>' +
        '<p class="muted">Vérification du catalogue uniquement. Clé conservée en mémoire pour ce projet.</p>';
      if (id !== modalId || !dialog.open) return;
      $('#options').innerHTML = options;
      $('#provider').onchange = () => {
        $('#llm').value = providers[$('#provider').value].default;
        $('#secret').value = ''; $('#consent').checked = false;
      };
    }
    if (id !== modalId || !dialog.open) return;
    if (mode !== 'api') $('#options').innerHTML = options;
    $('#options').insertAdjacentHTML('beforeend', primary('model', mode === 'tools' ?
      'Utiliser les outils QGIS' : 'Vérifier et utiliser'));
    const button = $('[data-act="model"]');
    button.onclick = () => {
      if (running()) return notice('Une demande est en cours.');
      const data = {mode};
      if (mode !== 'tools') data.name = $('#llm').value.trim();
      if (mode === 'api') {
        if (!$('#consent').checked || !$('#secret').value.trim() || !data.name)
          return notice('Vérifiez le modèle, la clé et votre accord.');
        data.provider = $('#provider').value; data.consent = true;
        data.key = $('#secret').value.trim(); $('#secret').value = '';
      }
      button.disabled = true;
      write(async () => {
        await saveDraft();
        if (id !== modalId || !dialog.open) return;
        const result = await request('spatial/model', Object.assign(data, {version:state.version}));
        accept(result);
        if (id === modalId) dialog.close();
        notice(result.model.label + ' · moteur sélectionné');
      }).finally(() => { delete data.key; button.disabled = false; });
    };
  }

  function action(button) {
    const d = button.dataset;
    if (d.act === 'close') return dialog.close();
    if (!state) return notice('Ouvrez GSIE Spatial depuis QGIS.');
    if (d.view) return write(async () => {
      await saveDraft();
      await request('spatial/switch', {view:d.view});
      notice(d.view === 'atlas' ? 'Discussion ouverte dans QGIS' : 'Discussion ouverte dans le navigateur');
    });
    if (d.mode) return settings(d.mode);
    if (d.ask) return openLayers(d.ask);
    if (d.option !== undefined) {
      const turn = latest(chat()), option = turn.result.options[Number(d.option)];
      return write(async () => {
        if (latest(chat()) !== turn) return notice('La question a changé.');
        await session('respond', {selected_option:option, request_id:uid()});
      });
    }
    if (d.report !== undefined) {
      const md = chat().turns[Number(d.report)].result.report_markdown;
      const link = document.createElement('a');
      link.href = URL.createObjectURL(new Blob([md], {type:'text/markdown;charset=utf-8'}));
      link.download = 'GSIE-Spatial-bilan.md'; link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 15000);
      return;
    }
    if (d.remove) {
      modal('Supprimer la discussion ?', '<p>La discussion sera supprimée des deux vues.</p>' +
        '<button class="full primary" data-delete="' + esc(d.remove) + '">Supprimer la discussion</button>');
      return;
    }
    if (d.select || d.delete || d.act === 'new') return write(async () => {
      await saveDraft();
      await session(d.select ? 'select' : d.delete ? 'delete' : 'new', {id:d.select || d.delete || uid()});
      dialog.close(); input.focus();
    });
    switch (d.act) {
      case 'history': return history();
      case 'settings': case 'connect': return settings();
      case 'recover': {
        const previous = input.value;
        input.value = backup; backup = previous;
        edited(); input.focus(); return;
      }
      case 'add': case 'layers': return openLayers(d.act);
      case 'catalog':
        if (input.value.trim()) backup = input.value;
        return start('Liste les couches');
      case 'about':
        return modal('Votre session QGIS', '<p>Aurore et Atlas partagent les messages, le brouillon et le moteur tant que ce projet reste ouvert sur cet ordinateur.</p>' +
          '<p>Les discussions restent en mémoire et expirent après 12 h d’inactivité. Changer de projet ou arrêter l’extension efface la session et la clé. Téléchargez les bilans à conserver.</p>' +
          '<p>Les commandes reconnues sont traitées dans QGIS. Pour une question libre, le modèle choisi peut consulter des métadonnées et des statistiques. Vérifiez ses conclusions.</p>' +
          primary('connect', 'Choisir le moteur'));
    }
  }
  document.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || button.disabled) return;
    Promise.resolve().then(() => action(button)).catch(e => {
      if ($('#options p')) $('#options p').textContent = 'Sélectionnez un autre moteur ou réessayez.';
      notice(e.message || 'Action indisponible.');
    });
  });
  async function boot() {
    controls();
    await poll();
    if (!state) return setTimeout(boot, 1700);
    window.gsieReady = true;
    if (location.hash === '#settings') {
      settings().catch(e => notice(e.message));
      window.history.replaceState(null, '', location.pathname + location.search);
    }
    refreshLayers().catch(() => {});
    const repeat = async () => {
      await poll();
      setTimeout(repeat, document.hidden ? 1600 : 650);
    };
    setTimeout(repeat, 650);
  }
  boot();
})();
