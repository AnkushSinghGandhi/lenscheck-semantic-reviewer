// The SVG starts with a complete, still review for reduced motion and no JS.
(() => {
  const history = document.querySelector('.history');
  if (!history.animate) return;

  const track = history.querySelector('#branch-track');
  const lens = history.querySelector('#lens');
  const commits = [...track.querySelectorAll('circle')];
  const toggle = document.querySelector('.motion-toggle');
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const animations = [];
  let visible = true;
  let paused = reduced.matches;

  function animate(element, frames) {
    const animation = element.animate(frames, {duration: 8400, iterations: Infinity});
    animation.pause();
    animations.push(animation);
  }

  function build() {
    // Draw out of main, revealing each commit as the line reaches it.
    animate(track.querySelector('path'), [
      {strokeDashoffset: '1', offset: 0}, {strokeDashoffset: '0', offset: .2},
      {strokeDashoffset: '0', offset: 1}
    ]);
    animate(track, [{opacity: 1, offset: 0}, {opacity: 1, offset: .94}, {opacity: 0, offset: 1}]);
    commits.forEach((commit, i) => {
      const arrival = .06 + i * .045;
      animate(commit, [
        {opacity: 0, offset: 0}, {opacity: 0, offset: arrival - .012},
        {opacity: 1, offset: arrival + .01}, {opacity: 1, offset: 1}
      ]);
    });
    animate(lens, [
      {opacity: 0, offset: 0}, {opacity: 0, offset: .06}, {opacity: 1, offset: .13},
      {opacity: 1, offset: .92}, {opacity: 0, offset: .98}, {opacity: 0, offset: 1}
    ]);

    // Move the enlarged copy in the opposite direction inside the glass.
    // Both use the same easing, so the commit beneath the lens stays aligned.
    function positions(direction) {
      const stops = commits.flatMap((commit, i) => {
        const x = commit.cx.baseVal.value;
        const y = commit.cy.baseVal.value;
        const start = .09 + .2 * i;
        return [[start, y + 2], [start + .1, y - 2]].map(([offset, height]) => ({
          offset, easing: 'ease-in-out',
          transform: 'translate(' + direction*x + 'px,' + direction*height + 'px)'
        }));
      });
      return [{...stops[0], offset: 0}, ...stops, {...stops[stops.length-1], offset: 1}];
    }
    animate(lens, positions(1));
    animate(lens.querySelector('use'), positions(-1));
  }

  function update() {
    if (!paused && visible && !animations.length) build();
    for (const animation of animations) {
      if (paused || !visible) animation.pause();
      else animation.play();
    }
    toggle.classList.toggle('paused', paused);
    toggle.title = (paused ? 'Play' : 'Pause') + ' branch animation';
    toggle.setAttribute('aria-label', toggle.title);
  }

  toggle.hidden = false;
  toggle.addEventListener('click', () => {
    paused = !paused;
    update();
  });
  reduced.addEventListener('change', () => {
    paused = reduced.matches;
    if (paused) animations.splice(0).forEach(animation => animation.cancel());
    update();
  });
  if ('IntersectionObserver' in window) {
    new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      update();
    }).observe(history);
  }
  update();
})();
