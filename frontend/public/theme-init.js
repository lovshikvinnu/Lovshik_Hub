(function () {
  var THEME_KEY = "hub_theme";
  var VALID = { light: true, dark: true, system: true };
  var stored = "system";

  try {
    var raw = window.localStorage.getItem(THEME_KEY);
    if (raw && Object.prototype.hasOwnProperty.call(VALID, raw)) {
      stored = raw;
    }
  } catch (_err) {
    stored = "system";
  }

  var resolved = stored;
  if (stored === "system") {
    try {
      resolved =
        window.matchMedia &&
        window.matchMedia("(prefers-color-scheme: light)").matches
          ? "light"
          : "dark";
    } catch (_err) {
      resolved = "dark";
    }
  }

  var root = document.documentElement;
  root.setAttribute("data-theme", resolved);
  root.setAttribute("data-theme-mode", stored);
  root.style.colorScheme = resolved;
})();
