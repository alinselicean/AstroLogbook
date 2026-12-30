window.i18n = (() => {
  let dict = {};
  let readyPromise = null;

  function getByPath(obj, path) {
    return path.split(".").reduce((acc, part) => (acc && acc[part] !== undefined ? acc[part] : undefined), obj);
  }

  function t(key, vars = {}) {
    let text = getByPath(dict, key);
    if (text === undefined) return key; // fallback vizibil doar dacă lipsește cheia
    return String(text).replace(/\{(\w+)\}/g, (_, k) => (vars[k] !== undefined ? vars[k] : `{${k}}`));
  }

  function applyI18n(root = document) {
    root.querySelectorAll("[data-i18n]").forEach((el) => {
      const val = t(el.getAttribute("data-i18n"));
      if (val !== el.getAttribute("data-i18n")) el.textContent = val;
    });
    root.querySelectorAll("[data-i18n-title]").forEach((el) => {
      el.title = t(el.getAttribute("data-i18n-title"));
    });
    root.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      el.placeholder = t(el.getAttribute("data-i18n-placeholder"));
    });
  }

  async function init(lang = "en") {
    readyPromise = fetch(`/static/locales/${lang}.json?v=${Date.now()}`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : {}))
      .then((data) => {
        dict = data || {};
        applyI18n();
      })
      .catch(() => {
        dict = {};
      });
    return readyPromise;
  }

  return { init, t, applyI18n };
})();