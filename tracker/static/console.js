// Starbase console. Browsers leave fullscreen whenever the page changes, so this page goes fullscreen once and
// shows the app in a frame: links change the frame, not this page, and fullscreen survives. The address bar and
// tab title follow the frame, so reloading keeps your place.
(() => {
  const frame = document.getElementById("app-frame");
  const splash = document.getElementById("splash");
  const reengage = document.getElementById("reengage");
  const canFull = typeof document.documentElement.requestFullscreen === "function";
  const isFull = () => Boolean(document.fullscreenElement);
  const showReengage = () => { reengage.hidden = !canFull || isFull() || frame.hidden; };

  function goFull() {
    if (canFull && !isFull()) document.documentElement.requestFullscreen().catch(() => {});
  }

  function start(full) {
    if (full) goFull(); // must run straight from the click, or the browser refuses
    if (frame.hidden) {
      frame.src = frame.dataset.src;
      frame.hidden = false;
      splash.hidden = true;
    }
    frame.focus();
    showReengage();
  }

  document.getElementById("engage").addEventListener("click", () => start(true));
  document.getElementById("windowed").addEventListener("click", () => start(false));
  reengage.addEventListener("click", () => { goFull(); frame.focus(); });
  document.addEventListener("fullscreenchange", showReengage);

  frame.addEventListener("load", () => {
    let loc;
    try { loc = frame.contentWindow.location; loc.pathname; } catch { return; } // another site: nothing to mirror
    if (loc.pathname.startsWith("/console")) { frame.src = "/"; return; } // never a console inside the console
    history.replaceState(null, "", "/console?next=" + encodeURIComponent(loc.pathname + loc.search + loc.hash));
    document.title = frame.contentDocument.title;
    showReengage();
  });
})();
