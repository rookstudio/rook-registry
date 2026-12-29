'use strict';

function explore() {
  const search = document.querySelector('.search input');
  const filter = document.querySelector('.filter');
  const total = document.querySelector('#total');
  const empty = document.querySelector('#empty');
  const feature = document.querySelector('.feature');
  const pager = document.querySelector('#pager');
  const slides = Array.from(feature.querySelectorAll('.slide'));
  const cards = Array.from(document.querySelectorAll('.card'), card => ({
    card, text: `${card.textContent} ${card.dataset.search}`.toLowerCase(),
  }));
  let index = 0;
  let kind = 'all';

  function rotate(step) {
    slides[index].hidden = true;
    cards[index].card.hidden = false;
    index = (index + step + slides.length) % slides.length;
    slides[index].hidden = false;
    cards[index].card.hidden = true;
    pager.querySelector('span').textContent = `${index + 1} / ${slides.length}`;
  }
  pager.querySelector('button:first-of-type').onclick = () => rotate(-1);
  pager.querySelector('button:last-of-type').onclick = () => rotate(1);
  pager.hidden = slides.length < 2;
  rotate(0);

  function update(save) {
    const query = search.value.trim();
    const terms = query.toLowerCase().split(/\s+/);
    feature.hidden = kind !== 'all' || Boolean(query);
    for (const button of filter.children) {
      button.setAttribute('aria-pressed', String(button.dataset.kind === kind));
    }
    let visible = 0;
    for (const {card, text} of cards) {
      card.hidden = (kind !== 'all' && card.dataset.kind !== kind) || !terms.every(t => text.includes(t));
      if (!card.hidden) visible++;
    }
    if (!feature.hidden) cards[index].card.hidden = true;
    empty.hidden = visible !== 0;
    total.textContent = String(visible);
    if (save) {
      // Keep search terms out of server logs and external requests, including on reload.
      const url = new URL(location.href);
      const params = new URLSearchParams();
      if (query) params.set('q', query);
      if (kind !== 'all') params.set('kind', kind);
      url.hash = params.toString();
      history.replaceState(null, '', url);
    }
  }
  function restore() {
    const params = new URLSearchParams(location.hash.slice(1));
    if (location.hash === '#main') return;
    search.value = (params.get('q') || '').slice(0, search.maxLength);
    const category = params.get('kind');
    kind = ['game', 'tool'].includes(category) ? category : 'all';
    update(false);
  }
  for (const button of filter.children) {
    button.onclick = () => { kind = button.dataset.kind; update(true); };
  }
  empty.querySelector('button').onclick = () => {
    kind = 'all';
    search.value = '';
    update(true);
    search.focus();
  };
  search.oninput = () => update(true);
  document.addEventListener('keydown', event => {
    if (event.key === '/' && !event.altKey && !event.ctrlKey && !event.metaKey && event.target !== search) {
      event.preventDefault();
      search.focus();
    }
  });
  window.addEventListener('hashchange', restore);
  window.addEventListener('pageshow', restore);
  filter.hidden = search.parentElement.hidden = false;
  restore();
}

if (document.querySelector('.feature')) explore();

const notice = document.querySelector('#notice');
const manual = document.querySelector('#manual');
let timer;
for (const button of document.querySelectorAll('[data-share], [data-copy]')) {
  button.hidden = false;
  button.onclick = async () => {
    const value = button.dataset.copy || location.href.split('#')[0].split('?')[0];
    manual.hidden = true;
    try {
      await navigator.clipboard.writeText(value);
      notice.textContent = button.dataset.copy ? 'Module ID copied' : 'Link copied';
      clearTimeout(timer);
      timer = setTimeout(() => { notice.textContent = ''; }, 2200);
    } catch {
      const field = manual.querySelector('input');
      manual.hidden = false;
      field.value = value;
      field.select();
      manual.querySelector('button').onclick = () => { manual.hidden = true; button.focus(); };
    }
  };
}
