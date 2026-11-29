// Before first paint: the same light/dark choice as the VIPCON device app (localStorage 'vipcon-theme'),
// else the system's preference.
(function () {
  var saved = null
  try { saved = localStorage.getItem('vipcon-theme') } catch (e) { /* storage blocked */ }
  var theme = saved === 'light' || saved === 'dark' ? saved
    : (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark')
  document.documentElement.setAttribute('data-theme', theme)
})()
