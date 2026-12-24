// Runs in <head> before the first paint, so there is no flash. Preference: system, light or dark.
(function () {
  // The app was called pandasexcel before: settings kept under the old name are taken over once.
  try {
    if (!localStorage.getItem('bamboosheet.moved')) {
      for (var old of Object.keys(localStorage)) {
        var now = old.replace(/^pandasexcel/, 'bamboosheet');
        if (now !== old && localStorage.getItem(now) === null) localStorage.setItem(now, localStorage.getItem(old));
      }
      localStorage.setItem('bamboosheet.moved', '1');
    }
  } catch (e) { /* storage blocked */ }
  var KEY = 'bamboosheet.theme';
  var mq = window.matchMedia('(prefers-color-scheme: dark)');
  function pref() { try { var v = localStorage.getItem(KEY); return v === 'light' || v === 'dark' ? v : 'system'; } catch (e) { return 'system'; } }
  function apply() {
    var p = pref();
    var t = p === 'system' ? (mq.matches ? 'dark' : 'light') : p;
    var root = document.documentElement;
    root.setAttribute('data-theme', t);
    root.setAttribute('data-theme-pref', p);
    var m = document.querySelector('meta[name="theme-color"]');
    if (m) m.setAttribute('content', t === 'dark' ? '#171240' : '#f3f2f8');
  }
  window.pandasTheme = {
    get: pref,
    set: function (v) { try { if (v === 'system') localStorage.removeItem(KEY); else localStorage.setItem(KEY, v); } catch (e) { /* storage blocked */ } apply(); },
  };
  mq.addEventListener('change', apply);
  window.addEventListener('storage', function (e) { if (e.key === KEY) apply(); });
  apply();
})();
