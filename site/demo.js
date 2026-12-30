/* The demo has no server. This answers the app's own requests from invented data, inside this page. Nothing is sent anywhere. */
(() => {
  const D = /*DEMO*/null, real = window.fetch.bind(window), wait = ms => new Promise(r => setTimeout(r, ms)), copy = x => JSON.parse(JSON.stringify(x))
  const S = {...D}; delete S.demoComments
  try { const l = JSON.parse(localStorage.hecDemoLists || 'null'); if (l?.films) S.lists = l } catch {}
  let moving = {running: false, done: 0, total: 0, GB: 0, moved: 0, current: '', message: ''}, cjob = {running: false}, stop = {}
  const src = id => S.sources.find(s => s.id === id), nope = t => { throw Error(t) }
  const only = 'That needs the installed app. This page is a demo with invented films.'
  const FOLDERS = {D1: {'': ['Channels', 'Films', 'Shows']}, D2: {'': ['New films', 'Old backups', 'Photos'], 'Old backups': ['Films 2019', 'Films 2020']}}
  const drives = [{serial: 'D1', letter: 'D:', root: 'D:\\', label: 'Film drive', total: 4e12, free: 1.31e12}, {serial: 'D2', letter: 'E:', root: 'E:\\', label: 'Downloads', total: 2e12, free: 6.4e11}]
  async function run(job, n, each, ms = 700) { Object.assign(job, {running: true, done: 0, total: n, message: ''}); for (let i = 0; i < n && !stop[job.name]; i++) { each(i, job); await wait(ms); job.done = i + 1 } job.running = false; stop[job.name] = false }
  const plan = ids => { const files = S.movies.filter(m => m.review && ids.includes(m.id)).map(m => ({id: m.id, kind: 'film', title: m.title, GB: m.GB, file: m.file, source: 'New films', to: 'Films', rel: `From Review/${m.title}/${m.file}`, home: 'D1:Films'}))
    return {files, GB: Math.round(files.reduce((n, f) => n + f.GB, 0) * 100) / 100, notes: files.length ? ['In this demo the move is only pretended.'] : [], ready: files.length > 0, free: 1310} }
  const said = v => D.demoComments[new URL(S.videos.find(x => x.id === v)?.url || 'https://x/?v=').searchParams.get('v')] || []
  const P = {
    state: () => ({...S, status: undefined}),
    status: () => ({folder: 'demo', version: S.version, checked: true, job: S.job, media: S.media, sources: S.sources, excel: '', moving, cjob}),
    storage: () => ({folder: 'C:\\Users\\You\\AppData\\Local\\Home Entertainment Center', items: [['inventory.json', 'The files found on your drives', 9e4, 0], ['lists.json', 'Your ratings, notes, Watched and Watch later', 6e3, 0], ['metadata.json', 'Plots, cast and scores', 4e4, 0], ['art/', 'Posters and thumbnails', 5.3e6, 104], ['comments.sqlite', 'Archived YouTube comments', 2.1e5, 0], ['Movies.xlsx', 'Excel copy', 5.4e4, 0]].map(([name, what, size, files]) => ({name, what, size, files, changed: '2026-12-26T12:00:00'}))}),
    drives: () => drives,
    folders: q => { const s = q.get('serial'), p = q.get('path') || '', d = drives.find(x => x.serial === s); return {serial: s, letter: d.letter, label: d.label, path: p, dirs: FOLDERS[s][p] || [], videos: FOLDERS[s][p] ? 0 : 12, kind: /show/i.test(p) ? 'show' : /channel/i.test(p) ? 'content' : 'film', split: []} },
    lists: b => { S.lists = {...b, scale: 100}; try { localStorage.hecDemoLists = JSON.stringify(S.lists) } catch {} },
    scan: b => { const l = b.id ? [src(b.id)] : S.sources; l.forEach(s => { s.scanning = true }); setTimeout(() => l.forEach(s => { s.scanning = false; s.scanned = new Date().toISOString() }), 2600) },
    stop: b => { stop.details = b.what === 'details' },
    enrich: () => { S.job.name = 'details'; run(S.job, 6, (i, j) => { j.current = S.movies[i * 4].title }).then(() => { S.job.message = 'Every invented title already has its poster and scores'; S.job.current = '' }) },
    gaps: () => { S.job.name = 'details'; S.job.mode = 'gaps'; run(S.job, 5, (i, j) => { j.current = S.movies[i * 5].title }, 500).then(() => { S.gaps.checked = new Date().toISOString().slice(0, 19); S.version++; S.job.mode = ''; S.job.message = 'Checked. The gaps here are invented too' }) },
    ideas: () => { S.job.name = 'details'; S.job.mode = 'ideas'; run(S.job, 5, (i, j) => { j.current = S.movies[i * 5].title }, 500).then(() => { S.ideas.checked = new Date().toISOString().slice(0, 19); S.version++; S.job.mode = ''; S.job.message = 'Checked. The suggestions here are invented too' }) },
    shortcuts: () => [],
    'update/check': () => ({version: S.release, notes: '', size: 0, newer: false}),
    keys: b => b.test ? {ok: true, checked: true, keys: S.keys} : nope('The demo takes no keys. In the app you add your own free key here.'),
    comments: b => { let l = copy(said(b.id)); const all = l, q = (b.q || '').toLowerCase()
      if (q) l = l.filter(c => [c, ...c.reply_list].some(x => (x.text + x.author).toLowerCase().includes(q)))
      l.sort(b.sort === 'new' ? (x, y) => y.published.localeCompare(x.published) : b.sort === 'old' ? (x, y) => x.published.localeCompare(y.published) : (x, y) => y.likes - x.likes)
      return {video: {last_fetched: '2026-12-26T09:00:00'}, comments: l.slice(b.offset || 0), total: l.length, counts: {comments: all.length, replies: all.reduce((n, c) => n + c.reply_list.length, 0), gone: all.filter(c => c.gone_since).length}} },
    'comments/top': () => Object.fromEntries(Object.entries(D.demoComments).map(([k, l]) => [k, l.filter(c => !c.gone_since).map(({author, text, likes}) => ({author, text, likes}))])),
    'comments/fetch': b => { cjob = {running: true, id: b.id, new: 0, calls: 1}; setTimeout(() => { cjob = {running: false, id: b.id, new: 0, calls: 1, message: 'Nothing new since last time.'} }, 2500) },
    'comments/stop': () => { cjob.running = false },
    'moves/plan': b => plan(b.ids || []),
    'moves/run': b => { const p = plan(b.ids || []); moving = {name: 'move', running: true, moved: 0, GB: p.GB, message: ''}
      run(moving, p.files.length, (i, j) => { j.current = p.files[i].title; const m = S.movies.find(x => x.id === p.files[i].id); Object.assign(m, {review: false, src: 'D1:Films', source: 'Films', added: '2026-12-26'}); src('D1:Films').count++; src('D2:New films').count--; j.moved++ }, 1100)
        .then(() => { S.version++; moving.current = ''; moving.message = `Moved ${moving.moved} to your Library` }) },
    'moves/stop': () => { stop.move = true },
    open: b => nope(b.action === 'folder' ? 'In the app this opens the folder on your drive.' : 'In the app this plays the file from your drive.'),
    excel: () => ({ok: true, message: ''}), quit: () => {},
  }
  window.fetch = async (u, o = {}) => {
    const url = new URL(u, location.href), at = url.pathname.indexOf('/api/')
    if (typeof u !== 'string' || !u.startsWith('/api/')) return real(u, o)
    if (url.pathname.endsWith('/quit')) { location.href = '../'; return new Promise(() => {}) }   // the cross goes back to the web page
    const f = P[url.pathname.slice(at + 5)], json = (x, status) => new Response(JSON.stringify(x), {status, headers: {'Content-Type': 'application/json'}})
    try { return json(f ? copy(f(o.body ? JSON.parse(o.body) : url.searchParams) ?? {ok: true}) : nope(only), 200) } catch (e) { return json({error: e.message}, 400) }
  }
  addEventListener('click', e => { const a = e.target.closest?.('a[href*="youtube.com/watch"]'); if (a) { e.preventDefault(); e.stopPropagation(); window.toast?.('An invented video, so there is nothing to open') } }, true)
  window.HEC_DEMO = copy(P.state())
})()
