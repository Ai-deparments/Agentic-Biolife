// Biolife dashboard — kichik yordamchi (CSP: faqat shu fayl, inline skript yo'q). Sahifa JS'siz ham ishlaydi.
"use strict";
document.addEventListener("click", function (e) {
  // «Nusxalash» tugmasi: data-nusxa="element-id" — input qiymati yoki matni buferga
  var b = e.target.closest("[data-nusxa]");
  if (!b) return;
  e.preventDefault();
  var el = document.getElementById(b.getAttribute("data-nusxa"));
  if (!el) return;
  var matn = "value" in el ? el.value : el.textContent;
  var tayyor = function () {
    var eski = b.getAttribute("data-matn") || b.textContent;
    b.setAttribute("data-matn", eski);
    b.classList.add("nusxalandi");
    b.lastChild.textContent = " Nusxalandi";
    setTimeout(function () { b.classList.remove("nusxalandi"); b.lastChild.textContent = " " + eski.trim(); }, 1800);
  };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(matn).then(tayyor, function () { el.select && el.select(); });
  } else if (el.select) {
    el.select();
    try { document.execCommand("copy"); tayyor(); } catch (x) { /* qo'lda nusxalanadi */ }
  }
});
// Senariy tahririda matn maydonlari matnga qarab o'sadi
function osir(t) { t.style.height = "auto"; t.style.height = (t.scrollHeight + 2) + "px"; }
document.addEventListener("input", function (e) { if (e.target.matches("textarea.osadi")) osir(e.target); });
document.addEventListener("DOMContentLoaded", function () {
  document.querySelectorAll("textarea.osadi").forEach(osir);
  // AI tugmasi: bosilganda kutish holati (javob 1-2 daqiqa)
  document.querySelectorAll("form[data-kutish]").forEach(function (f) {
    f.addEventListener("submit", function () {
      var b = f.querySelector("button");
      if (b) { b.disabled = true; b.classList.add("kutyapti"); b.lastChild.textContent = " " + f.getAttribute("data-kutish"); }
    });
  });
});
