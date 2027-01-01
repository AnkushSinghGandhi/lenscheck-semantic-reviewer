// Follow the system theme until the reader picks one here. Their choice is remembered.
// The inline head script applies the same rule before the first paint.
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
const systemDark = matchMedia('(prefers-color-scheme: dark)');
function applyTheme() {
  let choice;
  try { choice = localStorage.getItem('lc-site-theme'); } catch {}
  if (choice ? choice === 'dark' : systemDark.matches) root.dataset.theme = 'dark';
  else delete root.dataset.theme;
  syncTheme();
}
systemDark.addEventListener('change', applyTheme);
// Back/forward navigation can restore a page with the old theme.
window.addEventListener('pageshow', event => { if (event.persisted) applyTheme(); });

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
