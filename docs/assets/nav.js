// Docs site behaviour, no framework. Every page works without this file; it adds
// the theme button, mobile menu, copy buttons, heading links and "On this page".

// Light / dark button. Follows the system until the visitor picks one. The saved
// choice is applied by a one-line script in each page's <head>.
(function () {
  var btn = document.querySelector('.theme-btn');
  if (!btn) return;
  var root = document.documentElement;
  var system = matchMedia('(prefers-color-scheme: dark)');
  var SUN = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10ZM11 1h2v4h-2zM11 19h2v4h-2zM1 11h4v2H1zM19 11h4v2h-4zM3.5 4.9l1.4-1.4 2.9 2.9-1.4 1.4zM16.2 17.6l1.4-1.4 2.9 2.9-1.4 1.4zM3.5 19.1l2.9-2.9 1.4 1.4-2.9 2.9zM16.2 6.4l2.9-2.9 1.4 1.4-2.9 2.9z"/></svg>';
  var MOON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20.7 14.6A9 9 0 0 1 9.4 3.3a9 9 0 1 0 11.3 11.3Z"/></svg>';

  function isDark() {
    return root.dataset.theme ? root.dataset.theme === 'dark' : system.matches;
  }
  function render() {
    btn.innerHTML = isDark() ? SUN : MOON;
    btn.setAttribute('aria-label', isDark() ? 'Use light theme' : 'Use dark theme');
  }
  btn.addEventListener('click', function () {
    root.dataset.theme = isDark() ? 'light' : 'dark';
    try { localStorage.setItem('theme', root.dataset.theme); } catch (e) { /* storage blocked */ }
    render();
  });
  system.addEventListener('change', render);
  btn.hidden = false;
  render();
})();

// Mobile menu
(function () {
  var btn = document.querySelector('.hamburger');
  var sidebar = document.querySelector('.sidebar');
  var backdrop = document.querySelector('.backdrop');
  if (!btn || !sidebar || !backdrop) return;

  function setOpen(open) {
    sidebar.classList.toggle('open', open);
    backdrop.classList.toggle('show', open);
    btn.setAttribute('aria-expanded', String(open));
  }
  btn.addEventListener('click', function () { setOpen(!sidebar.classList.contains('open')); });
  backdrop.addEventListener('click', function () { setOpen(false); });
  sidebar.addEventListener('click', function (e) { if (e.target.closest('a')) setOpen(false); });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && sidebar.classList.contains('open')) { setOpen(false); btn.focus(); }
  });
})();

// Heading links and the "On this page" list
(function () {
  var article = document.querySelector('.layout .content');
  var toc = document.querySelector('.toc');
  if (!article || !toc) return;
  var headings = Array.from(article.querySelectorAll('h2[id], h3[id]'));
  var list = document.createElement('ul');

  var links = headings.map(function (h) {
    var date = h.querySelector('time');
    var label = (date ? h.firstChild.textContent : h.textContent).trim();

    var item = document.createElement('li');
    if (h.tagName === 'H3') item.className = 'sub';
    var link = document.createElement('a');
    link.href = '#' + h.id;
    link.textContent = label;
    item.appendChild(link);
    list.appendChild(item);

    var anchor = document.createElement('a');
    anchor.className = 'anchor';
    anchor.href = '#' + h.id;
    anchor.textContent = '#';
    anchor.setAttribute('aria-label', 'Link to ' + label);
    h.appendChild(anchor);
    return link;
  });
  if (links.length < 2) return;

  var title = document.createElement('p');
  title.textContent = 'On this page';
  toc.append(title, list);

  var queued = false;
  function mark() {
    queued = false;
    var atEnd = innerHeight + scrollY >= document.documentElement.scrollHeight - 4;
    var current = -1;
    headings.forEach(function (h, i) {
      if (h.getBoundingClientRect().top < 140) current = i;
    });
    if (atEnd && scrollY > 0) current = headings.length - 1;
    links.forEach(function (a, i) { a.classList.toggle('current', i === current); });
  }
  addEventListener('scroll', function () {
    if (!queued) { queued = true; requestAnimationFrame(mark); }
  }, { passive: true });
  mark();
})();

// Copy button on every code block, except <pre class="output">
(function () {
  var COPY_ICON = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M0 6.75C0 5.784.784 5 1.75 5h1.5a.75.75 0 0 1 0 1.5h-1.5a.25.25 0 0 0-.25.25v7.5c0 .138.112.25.25.25h7.5a.25.25 0 0 0 .25-.25v-1.5a.75.75 0 0 1 1.5 0v1.5A1.75 1.75 0 0 1 9.25 16h-7.5A1.75 1.75 0 0 1 0 14.25Z"/><path d="M5 1.75C5 .784 5.784 0 6.75 0h7.5C15.216 0 16 .784 16 1.75v7.5A1.75 1.75 0 0 1 14.25 11h-7.5A1.75 1.75 0 0 1 5 9.25Zm1.75-.25a.25.25 0 0 0-.25.25v7.5c0 .138.112.25.25.25h7.5a.25.25 0 0 0 .25-.25v-7.5a.25.25 0 0 0-.25-.25Z"/></svg>';
  var CHECK_ICON = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M13.78 4.22a.75.75 0 0 1 0 1.06l-7.25 7.25a.75.75 0 0 1-1.06 0L2.22 9.28a.751.751 0 0 1 .018-1.042.751.751 0 0 1 1.042-.018L6 10.94l6.72-6.72a.75.75 0 0 1 1.06 0Z"/></svg>';

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'absolute';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy') ? resolve() : reject(); }
      catch (e) { reject(e); }
      document.body.removeChild(ta);
    });
  }

  document.querySelectorAll('pre:not(.output)').forEach(function (pre) {
    var block = pre.closest('.codeblock');
    if (!block) {
      block = document.createElement('div');
      block.className = 'codeblock';
      pre.replaceWith(block);
      block.appendChild(pre);
    }

    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'copy-btn';
    btn.setAttribute('aria-label', 'Copy to clipboard');
    btn.innerHTML = COPY_ICON;
    block.appendChild(btn);

    var resetTimer;
    btn.addEventListener('click', function () {
      copyText(pre.textContent).then(function () {
        btn.innerHTML = CHECK_ICON;
        btn.classList.add('copied');
        btn.setAttribute('aria-label', 'Copied');
        clearTimeout(resetTimer);
        resetTimer = setTimeout(function () {
          btn.innerHTML = COPY_ICON;
          btn.classList.remove('copied');
          btn.setAttribute('aria-label', 'Copy to clipboard');
        }, 2000);
      });
    });
  });
})();
