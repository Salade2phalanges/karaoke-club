/* Light / dark theme: loaded in the <head> to avoid a flash on load.
   The choice is remembered on each device (TV, PC, phone). */
(function () {
  const root = document.documentElement;
  const apply = (t) => {
    root.dataset.theme = t;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = t === "light" ? "#eef1f6" : "#080b12";
    document.querySelectorAll("[data-theme-toggle]").forEach((b) =>
      b.setAttribute("aria-checked", String(t === "light")));
  };
  apply(localStorage.getItem("karaokeTheme") || "dark");
  document.addEventListener("DOMContentLoaded", () => apply(root.dataset.theme));
  document.addEventListener("click", (e) => {
    if (!e.target.closest("[data-theme-toggle]")) return;
    const t = root.dataset.theme === "light" ? "dark" : "light";
    localStorage.setItem("karaokeTheme", t);
    apply(t);
  });
})();
