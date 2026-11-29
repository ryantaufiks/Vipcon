document.addEventListener('submit', (e) => {
  const msg = e.target.getAttribute('data-confirm')
  if (msg && !window.confirm(msg)) e.preventDefault()
})
document.addEventListener('click', (e) => {
  if (e.target.closest('[data-print]')) window.print()
  if (e.target.closest('[data-back]')) { e.preventDefault(); history.back() }
})
document.addEventListener('click', (e) => {
  if (!e.target.closest('[data-theme-toggle]')) return
  const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark'
  document.documentElement.setAttribute('data-theme', next)
  try { localStorage.setItem('vipcon-theme', next) } catch { /* storage blocked */ }
})
