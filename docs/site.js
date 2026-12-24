// Shared controls for the six static pages. No build or runtime dependencies.
const root = document.documentElement;
const theme = document.querySelector('.theme');
theme.setAttribute('aria-pressed', String(root.dataset.theme === 'dark'));
theme.addEventListener('click', () => {
  const next = root.dataset.theme === 'dark' ? 'light' : 'dark';
  root.dataset.theme = next;
  theme.setAttribute('aria-pressed', String(next === 'dark'));
  try { localStorage.setItem('lc-theme', next); } catch {}
});

const menu = document.querySelector('.menu');
const links = document.querySelector('.links');
const outline = document.querySelector('.toc-toggle');
const mobile = matchMedia('(max-width: 940px)');
function toggleMenu(open) {
  menu.setAttribute('aria-expanded', String(open));
  links.classList.toggle('open', open);
  if (open) outline?.setAttribute('aria-expanded', 'false');
}
menu.addEventListener('click', () => {
  const open = !links.classList.contains('open');
  toggleMenu(open);
  if (open) links.querySelector('a').focus();
});
mobile.addEventListener('change', () => toggleMenu(false));
outline?.addEventListener('click', () => {
  outline.setAttribute('aria-expanded', String(outline.getAttribute('aria-expanded') !== 'true'));
});
function closeOutside(event) {
  if (!menu.contains(event.target) && (!links.contains(event.target) || event.target.closest('a'))) {
    toggleMenu(false);
  }
  if (event.target.closest('a') || !event.target.closest('.reader aside')) {
    outline?.setAttribute('aria-expanded', 'false');
  }
}
document.addEventListener('click', closeOutside);
document.addEventListener('focusin', event => {
  if (!event.target.closest('.topbar')) toggleMenu(false);
  if (!event.target.closest('.reader aside')) outline?.setAttribute('aria-expanded', 'false');
});
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  if (links.classList.contains('open')) {
    toggleMenu(false);
    menu.focus();
  } else if (outline?.getAttribute('aria-expanded') === 'true') {
    outline.setAttribute('aria-expanded', 'false');
    outline.focus();
  }
});

document.querySelectorAll('[role=tablist]').forEach(list => {
  const tabs = [...list.querySelectorAll('[role=tab]')];
  function select(tab) {
    for (const item of tabs) {
      item.setAttribute('aria-selected', String(item === tab));
      item.tabIndex = item === tab ? 0 : -1;
      document.getElementById(item.getAttribute('aria-controls')).hidden = item !== tab;
    }
  }
  // Hash links to screenshot panels must reveal the corresponding tab.
  function openPanel() {
    const match = tabs.find(tab => '#' + tab.getAttribute('aria-controls') === location.hash || '#' + tab.id === location.hash);
    if (match) select(match);
  }
  openPanel();
  addEventListener('hashchange', openPanel);
  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => select(tab));
    tab.addEventListener('keydown', event => {
      const next = {ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: tabs.length - 1}[event.key];
      if (next === undefined) return;
      event.preventDefault();
      const target = tabs[(next + tabs.length) % tabs.length];
      select(target);
      target.focus();
    });
  });
});

// Keep commands in the HTML as the single source for both display and copy.
document.querySelectorAll('.reader pre').forEach(pre => {
  const box = document.createElement('div');
  box.className = 'snippet';
  const label = document.createElement('div');
  label.className = 'bar';
  const caption = document.createElement('span');
  const content = pre.textContent.trim();
  caption.textContent = pre.classList.contains('diagram') ? 'Side by side'
    : content.startsWith('{') ? 'JSON'
    : /^(name:|on:|jobs:)/.test(content) ? 'YAML'
    : /^(from |import |@|def |# settings)/.test(content) ? 'Python' : 'Terminal';
  label.append(caption);
  pre.before(box);
  box.append(label, pre);
});
document.querySelectorAll('.snippet, .quick').forEach(box => {
  const target = box.querySelector('pre,code');
  const copy = document.createElement('button');
  copy.type = 'button';
  copy.className = 'copy';
  copy.setAttribute('aria-label', 'Copy code');
  copy.title = 'Copy code';
  copy.setAttribute('aria-live', 'polite');
  const icon = '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 9h12v12H9zM15 5V3H3v12h2"/></svg>';
  const compact = box.classList.contains('quick');
  const label = compact ? '' : 'Copy';
  copy.innerHTML = icon + label;
  let timer;
  copy.addEventListener('click', async () => {
    clearTimeout(timer);
    try {
      await navigator.clipboard.writeText(target.textContent.trim());
      copy.innerHTML = '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m4 12 5 5L20 6"/></svg>' + (compact ? '' : 'Copied');
      copy.setAttribute('aria-label', 'Copied');
    } catch {
      const range = document.createRange();
      range.selectNodeContents(target);
      const selection = getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      copy.textContent = compact ? 'Ctrl+C' : 'Copy manually';
      copy.setAttribute('aria-label', 'Selected, copy manually');
    }
    timer = setTimeout(() => {
      copy.innerHTML = icon + label;
      copy.setAttribute('aria-label', 'Copy code');
    }, 1800);
  });
  (box.querySelector('.bar') || box).append(copy);
});

const pictures = document.querySelectorAll('.shot img, .shots img');
if (pictures.length) {
  const viewer = document.createElement('dialog');
  viewer.setAttribute('aria-label', 'Screenshot viewer');
  viewer.innerHTML = '<div class="viewer-top"><span></span><button class="icon" aria-label="Close preview"><svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 5l14 14M5 19 19 5"/></svg></button></div><div class="viewer-body" tabindex="0" role="group" aria-label="Screenshot"><img alt=""></div>';
  document.body.append(viewer);
  const image = viewer.querySelector('img');
  const zoom = document.createElement('button');
  zoom.type = 'button';
  zoom.className = 'icon';
  zoom.innerHTML = '<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 7v6m-3-3h6m3 6 5 5m-3-11a8 8 0 1 0-16 0 8 8 0 1 0 16 0"/></svg>';
  zoom.setAttribute('aria-label', 'Actual size');
  zoom.setAttribute('aria-pressed', 'false');
  const close = viewer.querySelector('button');
  close.addEventListener('click', () => viewer.close());
  viewer.addEventListener('click', e => {
    if (e.target === viewer) viewer.close();
  });
  close.before(zoom);
  zoom.addEventListener('click', () => {
    zoom.setAttribute('aria-pressed', String(image.classList.toggle('full')));
  });
  image.addEventListener('click', () => zoom.click());
  pictures.forEach(pic => {
    const button = document.createElement('button');
    button.className = 'zoom';
    button.setAttribute('aria-label', 'Enlarge ' + pic.alt);
    pic.before(button);
    button.append(pic);
    button.addEventListener('click', () => {
      image.src = pic.src;
      image.alt = pic.alt;
      image.classList.remove('full');
      zoom.setAttribute('aria-pressed', 'false');
      viewer.querySelector('span').textContent = pic.alt.split(':')[0];
      viewer.showModal();
      close.focus();
      viewer.querySelector('.viewer-body').scrollTo(0, 0);
    });
  });
}

document.querySelectorAll('table').forEach(table => {
  const container = document.createElement('div');
  container.className = 'table-wrap';
  table.before(container);
  container.append(table);
});

// Only add keyboard stops when content extends beyond the visible frame.
function updateScrollTarget(frame) {
  if (frame.scrollWidth > frame.clientWidth) {
    frame.tabIndex = 0;
  } else {
    frame.removeAttribute('tabindex');
  }
}
const frames = document.querySelectorAll('pre, .table-wrap');
if (window.ResizeObserver) {
  const observer = new ResizeObserver(entries => {
    for (const entry of entries) updateScrollTarget(entry.target);
  });
  frames.forEach(frame => observer.observe(frame));
} else {
  frames.forEach(updateScrollTarget);
  addEventListener('resize', () => frames.forEach(updateScrollTarget));
}

if (outline) {
  const aside = outline.closest('aside');
  const entries = [...aside.querySelectorAll('a[href^="#"]')].map(link =>
    ({link, target: document.getElementById(link.hash.slice(1))})
  ).filter(entry => entry.target);
  const filter = aside.querySelector('input[type=search]');
  if (filter) {
    filter.parentElement.hidden = false;
    const headings = [...aside.querySelectorAll('.toc-title')];
    const sections = headings.map(title => {
      const rows = [];
      for (let el = title.nextElementSibling; el?.matches('a'); el = el.nextElementSibling) {
        rows.push(el);
      }
      return { title, rows };
    });
    function filterLinks() {
      const term = filter.value.toLowerCase().trim();
      let count = 0;
      for (const { title, rows } of sections) {
        for (const row of rows) {
          const name = title.textContent + ' ' + row.textContent;
          row.hidden = !name.toLowerCase().includes(term);
          if (!row.hidden) count++;
        }
        title.hidden = rows.every(row => row.hidden);
      }
      filter.nextElementSibling.textContent = count ? '' : 'No matching sections';
    }
    filter.addEventListener('input', filterLinks);
    filter.addEventListener('keydown', event => {
      if (event.key === 'Enter') aside.querySelector('.toc a:not([hidden])')?.click();
    });
  }
  aside.querySelector('.toc').addEventListener('click', event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('a');
    const entry = entries.find(item => item.link === link);
    if (!entry) return;
    if (filter?.value) {
      filter.value = '';
      filter.dispatchEvent(new Event('input'));
    }
    // Move focus out of the closing menu. Let the anchor handle URL and scroll.
    entry.target.tabIndex = -1;
    entry.target.focus({preventScroll:true});
  });
  let active;
  function trackSection() {
    const offset = parseFloat(getComputedStyle(root).scrollPaddingTop) + 12;
    const current = entries.filter(entry => entry.target.getBoundingClientRect().top <= offset).pop();
    if (current === active) return;
    active?.link.removeAttribute('aria-current');
    active = current;
    if (!current) return;
    current.link.setAttribute('aria-current', 'location');
    if (!mobile.matches && !current.link.hidden && !filter?.value) {
      const y = current.link.getBoundingClientRect().top - aside.getBoundingClientRect().top;
      const inset = filter?.parentElement.offsetHeight || 0;
      if (y < inset || y > aside.clientHeight - 42) aside.scrollTop += y - aside.clientHeight / 3;
    }
  }
  addEventListener('scroll', trackSection, {passive:true});
  addEventListener('resize', trackSection);
  trackSection();
}

function openQuestion() {
  const el = document.getElementById(location.hash.slice(1));
  if (el?.matches('details')) el.open = true;
}
addEventListener('hashchange', openQuestion);
openQuestion();
// The static branch diagram is also the fallback for reduced motion and no JS.
const branchArt = document.querySelector('.branch-art');
if (branchArt) {
  const image = branchArt.querySelector('img');
  const source = image.getAttribute('src');
  const toggle = branchArt.querySelector('.motion');
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  let visible = !window.IntersectionObserver;
  let paused = false;
  function updateMotion() {
    const play = visible && !paused && !reduced.matches;
    const src = play ? source + '#playing' : source;
    if (image.getAttribute('src') !== src) image.src = src;
    toggle.hidden = reduced.matches;
    toggle.classList.toggle('paused', paused);
    toggle.setAttribute('aria-label', paused ? 'Play branch animation' : 'Pause branch animation');
  }
  toggle.addEventListener('click', () => {
    paused = !paused;
    updateMotion();
  });
  reduced.addEventListener('change', updateMotion);
  if (window.IntersectionObserver) {
    new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      updateMotion();
    }).observe(branchArt);
  }
  updateMotion();
}
