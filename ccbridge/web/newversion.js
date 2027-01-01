/* ccbridge run board: the one line that says the board now serves other files than those this page was loaded from (the
   app's window stays open for days). index.html carries the version it was served with, `transport.js` hands on the one the
   runs poll names (webversion.py). The page never reloads by itself: the line is a button in `#newver` (index.html, a polite
   live region at the foot of the rail), it takes no focus, and only its click loads the new page. Loaded after transport.js. */
(function () {
  "use strict";

  /** env: document, loaded (this page's version, "" none), reload(). */
  function create(env) {
    let button = null;

    /** What the board serves now; "" (it does not say) and the loaded version show nothing. */
    function heard(version) {
      const differs = !!(env.loaded && version && version !== env.loaded);
      if (differs === !!button) return;                 // already so: not drawn again, so not announced again
      const box = env.document.getElementById("newver");
      if (!box) return;
      if (differs) {
        button = env.document.createElement("button");
        button.setAttribute("type", "button");
        button.textContent = "New version. Click to reload";
        button.addEventListener("click", () => env.reload());
        box.append(button);
      } else {
        button.remove();
        button = null;
      }
      env.document.body.classList.toggle("has-newver", differs);
    }

    return { heard };
  }

  if (typeof module !== "undefined" && module.exports) { module.exports = { create }; return; }
  if (typeof window !== "object" || !window.document || !window.document.querySelector) return;     // the tests' bare pages
  const meta = window.document.querySelector('meta[name="ccb-version"]');
  window.ccbNewVersion = create({ document: window.document, loaded: meta ? meta.getAttribute("content") : "",
    reload: () => window.ccbTransport.reload() });
})();
