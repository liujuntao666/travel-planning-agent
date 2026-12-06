(function () {
  'use strict';

  var style = getComputedStyle(document.documentElement);
  function cssVar(name) {
    return style.getPropertyValue(name).trim();
  }

  /* ---------- Mermaid ---------- */
  if (window.mermaid) {
    mermaid.initialize({
      startOnLoad: true,
      securityLevel: 'loose',
      theme: 'base',
      fontFamily: '"InstrumentSans", "Microsoft YaHei", "PingFang SC", sans-serif',
      themeVariables: {
        primaryColor: cssVar('--accent-soft'),
        primaryTextColor: cssVar('--ink'),
        primaryBorderColor: cssVar('--accent'),
        lineColor: cssVar('--accent'),
        secondaryColor: cssVar('--accent2-soft'),
        tertiaryColor: cssVar('--bg'),
        background: cssVar('--bg2'),
        mainBkg: cssVar('--accent-soft'),
        nodeBorder: cssVar('--accent'),
        clusterBkg: cssVar('--bg'),
        clusterBorder: cssVar('--rule'),
        titleColor: cssVar('--ink'),
        edgeLabelBackground: cssVar('--bg2'),
        actorBkg: cssVar('--accent-soft'),
        actorBorder: cssVar('--accent'),
        actorTextColor: cssVar('--ink'),
        signalColor: cssVar('--accent'),
        signalTextColor: cssVar('--ink'),
        noteBkgColor: cssVar('--warn-soft'),
        noteBorderColor: cssVar('--warn'),
        fontSize: '14px'
      },
      flowchart: { curve: 'basis', padding: 14 },
      sequence: { actorMargin: 42, messageMargin: 32 }
    });
  }

  /* ---------- Copy code ---------- */
  document.querySelectorAll('.copy').forEach(function (button) {
    button.addEventListener('click', function () {
      var block = button.closest('.code-block');
      var code = block ? block.querySelector('pre code') : null;
      if (!code) return;
      var text = code.innerText;
      var done = function () {
        var original = button.textContent;
        button.textContent = '已复制';
        window.setTimeout(function () { button.textContent = original; }, 1400);
      };
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text).then(done).catch(function () { fallbackCopy(text, done); });
      } else {
        fallbackCopy(text, done);
      }
    });
  });

  function fallbackCopy(text, done) {
    var area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    try {
      document.execCommand('copy');
      done();
    } catch (err) {
      /* 忽略复制失败，保留可手动选择 */
    }
    document.body.removeChild(area);
  }

  /* ---------- Checklist persistence ---------- */
  var boxes = Array.prototype.slice.call(document.querySelectorAll('input[type="checkbox"][data-check]'));
  var storageKey = 'tech-sharing-playbook-checks-v1';
  var saved = {};
  try {
    saved = JSON.parse(localStorage.getItem(storageKey) || '{}');
  } catch (err) {
    saved = {};
  }

  boxes.forEach(function (box) {
    if (saved[box.getAttribute('data-check')]) {
      box.checked = true;
    }
    box.addEventListener('change', function () {
      saved[box.getAttribute('data-check')] = box.checked;
      try {
        localStorage.setItem(storageKey, JSON.stringify(saved));
      } catch (err) {
        /* 本地存储不可用时仍允许勾选 */
      }
      updateProgress();
    });
  });

  function updateProgress() {
    var prep = boxes.filter(function (box) { return box.getAttribute('data-check').indexOf('prep-') === 0; });
    var accept = boxes.filter(function (box) { return box.getAttribute('data-check').indexOf('accept-') === 0; });
    renderProgress(prep, 'checkCount', 'checkBar');
    renderProgress(accept, 'acceptCount', 'acceptBar');
  }

  function renderProgress(list, countId, barId) {
    if (!list.length) return;
    var checked = list.filter(function (box) { return box.checked; }).length;
    var count = document.getElementById(countId);
    var bar = document.getElementById(barId);
    if (count) count.textContent = checked + ' / ' + list.length;
    if (bar) bar.style.width = Math.round((checked / list.length) * 100) + '%';
  }

  updateProgress();

  /* ---------- TOC active state ---------- */
  var links = Array.prototype.slice.call(document.querySelectorAll('.toc a[href^="#"]'));
  var sections = links.map(function (link) {
    return document.querySelector(link.getAttribute('href'));
  }).filter(Boolean);

  if ('IntersectionObserver' in window && sections.length) {
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        links.forEach(function (link) {
          link.classList.toggle('active', link.getAttribute('href') === '#' + entry.target.id);
        });
      });
    }, { rootMargin: '-20% 0px -65% 0px', threshold: 0 });
    sections.forEach(function (section) { observer.observe(section); });
  }
})();
