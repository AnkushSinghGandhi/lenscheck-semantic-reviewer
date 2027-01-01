// Start the redesigned site in light mode. Only an explicit choice here overrides it.
// The inline head script applies that choice before the first paint.
const root = document.documentElement;
const themeButton = document.querySelector('.lc-theme:not(.menu-toggle)');

function syncTheme() {
  const dark = root.dataset.theme === 'dark';
  themeButton.setAttribute('aria-pressed', String(dark));
  // Keep the full-size link in sync with the visible screenshot.
  document.querySelectorAll('.capture img[data-dark]').forEach(img => {
    if (!img.dataset.light) img.dataset.light = img.getAttribute('src');
    const path = dark ? img.dataset.dark : img.dataset.light;
    if (img.getAttribute('src') !== path) img.src = path;
    img.parentElement.href = path;
  });
}

themeButton.addEventListener('click', () => {
  if (root.dataset.theme === 'dark') delete root.dataset.theme;
  else root.dataset.theme = 'dark';
  syncTheme();
  try { localStorage.setItem('lc-site-theme', root.dataset.theme || 'light'); } catch {}
});
syncTheme();
// Back/forward navigation can restore a page with the old theme.
window.addEventListener('pageshow', event => {
  if (!event.persisted) return;
  try {
    if (localStorage.getItem('lc-site-theme') === 'dark') root.dataset.theme = 'dark';
    else delete root.dataset.theme;
  } catch {}
  syncTheme();
});

const menu = document.querySelector('.menu-toggle');
const pages = document.getElementById('pages');
function toggleMenu(open) {
  menu.setAttribute('aria-expanded', String(open));
  pages.classList.toggle('open', open);
  if (open) pages.querySelector('a').focus();
}
menu.addEventListener('click', () => toggleMenu(!pages.classList.contains('open')));
document.addEventListener('click', e => {
  if (!menu.contains(e.target)) toggleMenu(false);
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && pages.classList.contains('open')) {
    toggleMenu(false);
    menu.focus();
  }
});
document.addEventListener('focusin', e => {
  if (!e.target.closest('nav')) toggleMenu(false);
});
