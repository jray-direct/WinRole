(function () {
  var nav = document.querySelector(".side-nav nav");
  if (!nav) return;
  var indicator = nav.querySelector(".nav-indicator");
  var links = Array.prototype.slice.call(nav.querySelectorAll(":scope > a"));
  if (!indicator || !links.length) return;

  var reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var root = document.documentElement;
  var current = links.filter(function (a) { return a.getAttribute("aria-current") === "page"; })[0] || null;
  var busy = false;
  var queued = null;
  var token = 0;
  var prefetched = new Map();

  function place(link, animate) {
    if (!link) return;
    if (!animate) indicator.style.transition = "none";
    indicator.style.width = link.offsetWidth + "px";
    indicator.style.height = link.offsetHeight + "px";
    indicator.style.transform = "translate(" + link.offsetLeft + "px, " + link.offsetTop + "px)";
    if (!animate) {
      indicator.getBoundingClientRect();
      indicator.style.transition = "";
    }
  }

  function absUrl(url) {
    return new URL(url, window.location.href).href;
  }

  function dirFor(url) {
    var path = new URL(url, window.location.href).pathname;
    var to = -1;
    links.forEach(function (a, i) {
      if (new URL(a.href).pathname === path) to = i;
    });
    var fromIndex = current ? links.indexOf(current) : -1;
    if (to < 0 || fromIndex < 0) return 1;
    if (to === fromIndex) return 0;
    return to > fromIndex ? 1 : -1;
  }

  function setActive(doc) {
    var active = doc.querySelector(".side-nav nav a[aria-current='page']");
    var path = "";
    if (active) path = new URL(active.getAttribute("href"), window.location.href).pathname;
    var match = null;
    links.forEach(function (a) {
      if (path && new URL(a.href).pathname === path) {
        a.setAttribute("aria-current", "page");
        match = a;
      } else {
        a.removeAttribute("aria-current");
      }
    });
    current = match;
    return match;
  }

  function runScripts(rootNode) {
    Array.prototype.slice.call(rootNode.querySelectorAll("script")).forEach(function (old) {
      var script = document.createElement("script");
      Array.prototype.forEach.call(old.attributes, function (attr) {
        script.setAttribute(attr.name, attr.value);
      });
      script.text = old.textContent;
      old.replaceWith(script);
    });
  }

  function fetchPage(url) {
    var key = absUrl(url);
    var hit = prefetched.get(key);
    if (hit && Date.now() - hit.at < 8000) return hit.promise;
    var promise = fetch(key, {
      credentials: "same-origin",
      headers: { "Accept": "text/html" }
    }).then(function (res) {
      var type = res.headers.get("content-type") || "";
      if (!res.ok || type.indexOf("text/html") === -1) throw new Error("nav");
      return res.text().then(function (html) { return { html: html, url: res.url }; });
    });
    prefetched.set(key, { at: Date.now(), promise: promise });
    promise.catch(function () { prefetched.delete(key); });
    return promise;
  }

  function pinStage(stage, mainEl) {
    var rect = mainEl.getBoundingClientRect();
    var bar = document.querySelector(".side-nav").getBoundingClientRect();
    var stacked = window.matchMedia("(max-width: 860px)").matches && bar.width > bar.height;
    var top = Math.max(rect.top, 0);
    if (stacked) top = Math.max(top, bar.bottom);
    stage.style.position = "fixed";
    stage.style.zIndex = "5";
    stage.style.top = top + "px";
    stage.style.left = rect.left + "px";
    stage.style.width = rect.width + "px";
    stage.style.height = Math.max(window.innerHeight - top, 0) + "px";
    return Math.max(top - rect.top, 0);
  }

  function drain() {
    if (!queued || busy) return;
    var next = queued;
    queued = null;
    go(next.url, next.push);
  }

  function go(url, push) {
    var my = ++token;
    var requested = absUrl(url);
    return fetchPage(requested).then(function (page) {
      if (my !== token) return;
      var finalUrl = new URL(page.url, window.location.href);
      if (finalUrl.origin !== window.location.origin) {
        window.location.href = requested;
        return;
      }
      var doc = new DOMParser().parseFromString(page.html, "text/html");
      var nextMain = doc.querySelector("main");
      if (!nextMain || !doc.querySelector(".side-nav nav")) {
        window.location.href = page.url;
        return;
      }
      var dest = finalUrl.pathname + finalUrl.search + finalUrl.hash;
      if (busy) {
        queued = { url: dest, push: push };
        return;
      }
      play(doc, nextMain, dest, dirFor(dest), push);
    }).catch(function () {
      if (my !== token) return;
      window.location.href = requested;
    });
  }

  function play(doc, nextMain, dest, dir, push) {
    var outgoing = document.querySelector("main");
    if (!outgoing) {
      window.location.href = dest;
      return;
    }
    busy = true;
    window.__navGen = (window.__navGen || 0) + 1;
    var bodyClass = doc.body ? doc.body.className : "";
    var incoming = document.adoptNode(nextMain);
    var match = setActive(doc);
    document.title = doc.title || document.title;
    if (push) history.pushState({ tab: match ? links.indexOf(match) : -1 }, "", dest);
    prefetched.delete(absUrl(dest));

    if (reduce) {
      incoming.classList.add("nav-settled");
      outgoing.replaceWith(incoming);
      document.body.className = bodyClass;
      window.scrollTo(0, 0);
      place(match, false);
      try { runScripts(incoming); } catch (err) {}
      busy = false;
      drain();
      return;
    }

    var stage = document.createElement("div");
    stage.className = "nav-stage";
    stage.style.pointerEvents = "none";
    outgoing.classList.add("nav-settled");
    var kept = pinStage(stage, outgoing);
    outgoing.parentNode.insertBefore(stage, outgoing);
    root.setAttribute("data-nav-swap", "");

    outgoing.style.transition = "none";
    incoming.style.transition = "none";
    if (dir === 0) {
      incoming.style.opacity = "0";
    } else {
      incoming.style.transform = dir > 0 ? "translate3d(0,100%,0)" : "translate3d(0,-100%,0)";
    }
    stage.appendChild(outgoing);
    stage.appendChild(incoming);
    stage.getBoundingClientRect();
    if (!document.body.classList.contains("split-jobs")) outgoing.scrollTop = kept;

    var done = false;
    function finish() {
      if (done) return;
      done = true;
      incoming.removeEventListener("transitionend", onEnd);
      incoming.classList.add("nav-settled");
      incoming.style.transition = "";
      incoming.style.transform = "";
      incoming.style.opacity = "";
      stage.replaceWith(incoming);
      document.body.className = bodyClass;
      root.removeAttribute("data-nav-swap");
      window.scrollTo(0, 0);
      try { runScripts(incoming); } catch (err) {}
      busy = false;
      drain();
    }
    function onEnd(ev) {
      if (ev.target !== incoming) return;
      if (dir === 0 ? ev.propertyName !== "opacity" : ev.propertyName !== "transform") return;
      finish();
    }
    incoming.addEventListener("transitionend", onEnd);
    window.setTimeout(finish, dir === 0 ? 420 : 720);

    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        if (done) return;
        if (dir === 0) {
          outgoing.style.transition = "opacity .28s ease";
          incoming.style.transition = "opacity .28s ease";
          outgoing.style.opacity = "0";
          incoming.style.opacity = "1";
        } else {
          outgoing.style.transition = "";
          incoming.style.transition = "";
          outgoing.style.transform = dir > 0 ? "translate3d(0,-100%,0)" : "translate3d(0,100%,0)";
          incoming.style.transform = "translate3d(0,0,0)";
        }
        place(match, true);
      });
    });
  }

  place(current, false);
  nav.classList.add("is-ready");
  if (current && history.replaceState) {
    history.replaceState({ tab: links.indexOf(current) }, "", window.location.href);
  }
  if ("scrollRestoration" in history) history.scrollRestoration = "manual";

  window.addEventListener("resize", function () {
    if (!busy) place(current, false);
  });
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(function () {
      if (!busy) place(current, false);
    });
  }

  function arm(link) {
    link.addEventListener("pointerenter", function () { fetchPage(link.href); });
    link.addEventListener("focus", function () { fetchPage(link.href); });
    link.addEventListener("click", function (e) {
      if (e.defaultPrevented || e.button !== 0) return;
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      if (link.target && link.target !== "_self") return;
      var dest = absUrl(link.href);
      var here = window.location.pathname + window.location.search;
      var there = new URL(dest).pathname + new URL(dest).search;
      if (here === there) {
        e.preventDefault();
        return;
      }
      e.preventDefault();
      if (busy) {
        queued = { url: dest, push: true };
        return;
      }
      go(dest, true);
    });
  }

  links.forEach(arm);
  var brand = document.querySelector(".side-nav .brand");
  if (brand) arm(brand);

  window.addEventListener("popstate", function () {
    var dest = window.location.href;
    if (busy) {
      queued = { url: dest, push: false };
      return;
    }
    go(dest, false);
  });

  function warm() {
    links.forEach(function (a) {
      if (a !== current) fetchPage(a.href);
    });
  }
  if (window.requestIdleCallback) requestIdleCallback(warm, { timeout: 1500 });
  else window.setTimeout(warm, 500);
})();
