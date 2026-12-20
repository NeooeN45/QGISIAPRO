const paths={
 web:'M4 3.5h16q2 0 2 2v13q0 2-2 2H4q-2 0-2-2v-13q0-2 2-2M2 9h20M5.5 6.3h.1m3 0h.1',
 dock:'M4 3.5h16q2 0 2 2v13q0 2-2 2H4q-2 0-2-2v-13q0-2 2-2M15 4v16M18.5 8h.1m-.1 3h.1',
 floating:'M2 12V6q0-2 2-2h16q2 0 2 2v6M7 14h10a3.5 3.5 0 0 1 0 7H7a3.5 3.5 0 0 1 0-7M7 17.5h.2',
 history:'M3 11a9 9 0 1 1 2.3 7M3 5.7V11h5.3M12 7v5l3 2',
 new:'M11 4H5a2 2 0 0 0-2 2v13q0 2 2 2h13q2 0 2-2v-6M17 3a2.53 2.53 0 0 1 3.6 3.6l-9.5 9.5L7 17l.9-4.1Z',
 settings:'M9 5V3m0 18v-9M4 8h1m8 0h7M4 16h7m8 0h1m-5-4V3m0 18v-2M6 8a3 3 0 1 0 6 0 3 3 0 1 0-6 0m6 8a3 3 0 1 0 6 0 3 3 0 1 0-6 0',
 layers:'m2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
 down:'m6 9 6 6 6-6',plus:'M12 4v16M4 12h16',minus:'M4 12h16',
 cpu:'M7 5h10q2 0 2 2v10q0 2-2 2H7q-2 0-2-2V7q0-2 2-2M9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3',
 send:'M21 3 14.5 21 11 13 3 9.5 21 3ZM11 13 21 3',
 compare:'M9 5H4q-1 0-1 1v12q0 1 1 1h5M15 5h5q1 0 1 1v12q0 1-1 1h-5M12 2v20M6 9h2m8 6h2',
 check:'m12 2 8 3v6q0 7-8 11-8-4-8-11V5ZM8.7 11.5l2.4 2.4 4.7-5',
 buffer:'M2.5 12a9.5 9.5 0 1 1 19 0 9.5 9.5 0 1 1-19 0M7 12a5 5 0 1 0 10 0 5 5 0 1 0-10 0M12 12h.01',
 heart:'M12 21C9 18 2 14 2 8.5a5.5 5.5 0 0 1 10-3 5.5 5.5 0 0 1 10 3C22 14 15 18 12 21Z',
 info:'M2.5 12a9.5 9.5 0 1 1 19 0 9.5 9.5 0 1 1-19 0M12 11v5m0-9h.01',
 close:'m6 6 12 12M6 18 18 6',stop:'M6 6h12v12H6z',
 ok:'m4 12 5 5L20 6',cloud:'M7 19a5 5 0 0 1-1-10 6.7 6.7 0 0 1 13 2 4.2 4.2 0 0 1-1 8Z',
 flip:'M3 5h18v14H3ZM9 5v14m6-14v14',minimise:'M5 15h14',
 focus:'M3 9V4h5m8 0h5v5M3 15v5h5m8 0h5v-5M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0',
 copy:'M9 9h12v12H9zM15 5V3H3v12h2',note:'M6 3h8l5 5v13H5V3ZM14 3v6h5M9 13h6m-6 4h4',
 message:'M4 4h16q1 0 1 2v10q0 2-2 2H9l-6 4V6q0-2 1-2Z',trash:'M3 6h18M9 6V3h6v3m3 0-1 15H7L6 6m4 4v7m4-7v7',
 eye:'M2 12q10-16 20 0-10 16-20 0ZM9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0',
 spark:'m10 3 2.6 7.4L20 13l-7.4 2.6L10 23l-2.6-7.4L0 13l7.4-2.6ZM19 1v6m-3-3h6'
};
const icon=k=>'<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" class="i-'+k+'"><path d="'+paths[k]+'"/></svg>';
document.querySelectorAll('i[data-i]').forEach(n=>n.outerHTML=icon(n.dataset.i));
