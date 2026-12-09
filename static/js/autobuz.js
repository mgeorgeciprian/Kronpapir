/* Autobuzul 20: ține la zi „următoarele plecări” fără reîncărcarea paginii.
   Fiecare [data-bus] are orele zilei de lucru și de weekend (JSON) și un <ol data-bus-next>.
   Ora e a României, oricare ar fi fusul vizitatorului. Fără JS rămâne lista randată pe server. */
(function () {
  if (window.kpBus) return;  // scriptul poate apărea de două ori pe prima pagină (mobil + desktop)
  window.kpBus = true;
  var boxes = document.querySelectorAll('[data-bus]');
  if (!boxes.length) return;

  function nowRo() {
    var p = {};
    new Intl.DateTimeFormat('en-GB', {
      timeZone: 'Europe/Bucharest', weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
    }).formatToParts(new Date()).forEach(function (x) { p[x.type] = x.value; });
    return { weekend: p.weekday === 'Sat' || p.weekday === 'Sun', min: (+p.hour) * 60 + (+p.minute) };
  }

  function toMin(t) { var a = t.split(':'); return (+a[0]) * 60 + (+a[1]); }

  function inText(m) {
    if (m < 1) return 'acum';
    if (m < 60) return 'în ' + m + ' min';
    var h = Math.floor(m / 60), r = m % 60;
    return 'în ' + h + ' h' + (r ? ' ' + r + ' min' : '');
  }

  function render() {
    var n = nowRo();
    boxes.forEach(function (box) {
      var list = box.querySelector('[data-bus-next]');
      if (!list) return;
      var times = JSON.parse(box.getAttribute(n.weekend ? 'data-weekend' : 'data-lucru') || '[]');
      var limit = +(box.getAttribute('data-limit') || 4);
      var next = times.filter(function (t) { return toMin(t) > n.min; }).slice(0, limit);
      list.innerHTML = '';
      next.forEach(function (t, i) {
        var li = document.createElement('li');
        if (i === 0) li.className = 'first';
        var b = document.createElement('b'); b.textContent = t;
        var s = document.createElement('span'); s.textContent = inText(toMin(t) - n.min);
        li.appendChild(b); li.appendChild(s); list.appendChild(li);
      });
      var done = box.querySelector('[data-bus-done]');
      if (done) done.hidden = next.length > 0;
    });
  }

  render();
  setInterval(render, 30000);
})();
