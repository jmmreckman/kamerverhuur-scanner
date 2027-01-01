/* Tegels herschikken: tegel ingedrukt houden (touch of muis) en dan slepen.
   Gebruik: een container met data-volgorde-url en daarin tegels met data-sleutel.
   Na het loslaten gaat {volgorde: [sleutel, ...]} als JSON naar die url. */
(function () {
  const VERTRAGING = 450, DREMPEL = 8;
  let kandidaat = null, start = null, timer = null, sleep = null, netGesleept = false;

  function tegelVan(el) {
    const t = el && el.closest("[data-volgorde-url] > [data-sleutel]");
    return t && !t.classList.contains("tegel-plek") ? t : null;
  }

  document.addEventListener("pointerdown", e => {
    const t = tegelVan(e.target);
    if (!t || e.button > 0) return;
    kandidaat = t; start = {x: e.clientX, y: e.clientY};
    timer = setTimeout(begin, VERTRAGING);
  });
  document.addEventListener("pointermove", e => {
    if (sleep) { beweeg(e.clientX, e.clientY); return; }
    if (kandidaat && (Math.abs(e.clientX - start.x) > DREMPEL || Math.abs(e.clientY - start.y) > DREMPEL)) annuleer();
  });
  document.addEventListener("pointerup", eind);
  document.addEventListener("pointercancel", () => { if (!sleep) annuleer(); });
  document.addEventListener("touchmove", e => { if (sleep) e.preventDefault(); }, {passive: false});
  // Geen linkmenu bij lang drukken, en na het slepen de klik (= tegel openen) inslikken.
  document.addEventListener("contextmenu", e => { if (tegelVan(e.target)) e.preventDefault(); });
  document.addEventListener("click", e => {
    if (netGesleept && tegelVan(e.target)) { e.preventDefault(); e.stopPropagation(); }
  }, true);
  document.addEventListener("dragstart", e => { if (tegelVan(e.target)) e.preventDefault(); });

  function annuleer() { clearTimeout(timer); kandidaat = null; }

  function begin() {
    const t = kandidaat; if (!t) return;
    const r = t.getBoundingClientRect();
    const plek = document.createElement("div");
    plek.className = "tegel-plek"; plek.style.height = r.height + "px";
    t.parentNode.insertBefore(plek, t);
    t.classList.add("tegel-sleept");
    t.style.width = r.width + "px"; t.style.left = r.left + "px"; t.style.top = r.top + "px";
    sleep = {t, plek, lijst: t.parentNode, dx: start.x - r.left, dy: start.y - r.top};
    if (navigator.vibrate) navigator.vibrate(25);
  }

  function beweeg(x, y) {
    const {t, plek, lijst} = sleep;
    t.style.left = (x - sleep.dx) + "px"; t.style.top = (y - sleep.dy) + "px";
    const doel = tegelVan(document.elementFromPoint(x, y));
    if (doel && doel !== t && doel.parentNode === lijst) {
      const r = doel.getBoundingClientRect();
      const naastElkaar = r.width < lijst.getBoundingClientRect().width * 0.7;
      const ervoor = naastElkaar ? x < r.left + r.width / 2 : y < r.top + r.height / 2;
      const ref = ervoor ? doel : doel.nextSibling;
      if (ref !== plek && plek.nextSibling !== ref) lijst.insertBefore(plek, ref);
    }
    const rand = 70;
    if (y < rand) window.scrollBy(0, -12); else if (y > innerHeight - rand) window.scrollBy(0, 12);
  }

  function eind() {
    if (!sleep) { annuleer(); return; }
    const {t, plek, lijst} = sleep; sleep = null; kandidaat = null;
    lijst.insertBefore(t, plek); plek.remove();
    t.classList.remove("tegel-sleept"); t.style.width = t.style.left = t.style.top = "";
    netGesleept = true; setTimeout(() => { netGesleept = false; }, 300);
    const volgorde = [...lijst.querySelectorAll(":scope > [data-sleutel]")].map(k => k.dataset.sleutel);
    fetch(lijst.dataset.volgordeUrl, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({volgorde}),
    }).catch(() => {});
  }
})();
