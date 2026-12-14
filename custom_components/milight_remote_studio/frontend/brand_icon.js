/* Auto-patch HA Integrations page 'icon not available' fallback for local custom integration milight_remote_studio */
(function patchHaIntegrationBrandIcon() {
  if (typeof window === "undefined" || window.__mlrsBrandIconObserver) return;
  const ICON_URL = "/milight_remote_studio_static/miboxer_logo.svg?v=2";
  function scanNode(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll("img").forEach((img) => {
      const s = String(img.getAttribute("src") || "");
      if (s.includes("milight_remote_studio") && s.includes("brands.home-assistant.io")) {
        img.src = ICON_URL;
        img.removeAttribute("srcset");
        img.style.borderRadius = "12px";
        img.hidden = false;
        const sib = img.parentElement && img.parentElement.querySelector(".placeholder, [slot='icon']");
        if (sib && sib !== img) sib.style.display = "none";
      }
    });
    root.querySelectorAll("*").forEach((el) => {
      if (el.shadowRoot) scanNode(el.shadowRoot);
    });
  }
  window.__mlrsBrandIconObserver = setInterval(() => {
    if (location.pathname.startsWith("/config/")) scanNode(document);
  }, 900);
})();
