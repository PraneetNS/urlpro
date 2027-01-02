// Runs before the page is drawn, so a saved theme does not flash the other one first.
(function () {
  try {
    var saved = localStorage.getItem("shorttrace-theme");
    if (saved === "dark" || saved === "light") {
      document.documentElement.dataset.theme = saved;
    }
  } catch (e) {}
})();
