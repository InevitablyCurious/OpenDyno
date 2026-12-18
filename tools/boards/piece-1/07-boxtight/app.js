// 07-boxtight — the board is sized by SCRIPT only: width computed from window size,
// height = width / 1.4. CSS sets no width, aspect-ratio or container units on the board.
(function () {
  var RATIO = 1.4;
  var WIDTH_SHARE = 0.8;
  var EDGE_GAP = 16; // breathing room above/below the board inside the area below the header

  var frame = document.querySelector(".frame");

  function sizeBoard() {
    if (!frame) return;
    var header = document.getElementById("header");
    var headerH = header ? header.offsetHeight : 0;
    var availH = Math.max(0, window.innerHeight - headerH - EDGE_GAP);
    var w = Math.min(window.innerWidth * WIDTH_SHARE, RATIO * availH);
    w = Math.floor(w);
    frame.style.width = w + "px";
    frame.style.height = Math.floor(w / RATIO) + "px";
  }

  var timer = null;
  function scheduleSize() {
    if (timer !== null) clearTimeout(timer);
    timer = setTimeout(function () {
      timer = null;
      sizeBoard();
    }, 120);
  }

  sizeBoard();
  window.addEventListener("resize", scheduleSize);
})();
