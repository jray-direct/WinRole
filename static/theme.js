(function () {
  var btn = document.getElementById("theme-toggle");
  if (!btn) return;
  var root = document.documentElement;

  function apply(dark) {
    root.setAttribute("data-bs-theme", dark ? "dark" : "light");
    var meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.setAttribute("content", dark ? "dark" : "light");
    btn.setAttribute("aria-pressed", dark ? "true" : "false");
    try {
      localStorage.setItem("winrole-theme", dark ? "dark" : "light");
    } catch (e) {}
  }

  apply(root.getAttribute("data-bs-theme") === "dark");
  btn.addEventListener("click", function () {
    apply(root.getAttribute("data-bs-theme") !== "dark");
  });
})();
