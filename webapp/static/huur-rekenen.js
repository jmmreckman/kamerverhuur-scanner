// Totale huur = kale huur + servicekosten, waarborgsom = 2x kale huur.
// Rekent mee zodra kale huur of servicekosten wordt aangepast; de uitkomst
// blijft daarna gewoon met de hand aan te passen.
(function () {
  function lees(v) {
    v = (v || "").replace(/[€\s]/g, "");
    if (v.indexOf(",") !== -1) v = v.replace(/\./g, "").replace(",", ".");
    var n = parseFloat(v);
    return isNaN(n) ? null : n;
  }
  function geld(n, euro) {
    return (euro ? "€" : "") + n.toLocaleString("nl-NL", {minimumFractionDigits: 2, maximumFractionDigits: 2});
  }
  window.huurRekenen = function (kaleId, serviceId, totaalId, borgId, zonderEuro) {
    var kale = document.getElementById(kaleId), service = document.getElementById(serviceId);
    var totaal = document.getElementById(totaalId), borg = document.getElementById(borgId);
    function reken() {
      var k = lees(kale.value), s = lees(service.value);
      if (k === null) return;
      if (totaal) totaal.value = geld(k + (s || 0), !zonderEuro);
      if (borg) borg.value = geld(k * 2, !zonderEuro);
    }
    [kale, service].forEach(function (el) { if (el) el.addEventListener("input", reken); });
  };
})();
