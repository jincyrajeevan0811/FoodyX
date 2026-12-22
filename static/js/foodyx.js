/* FoodyX shared UI behaviour */
(function () {
  "use strict";

  // ---- theme (saved per browser)
  function getTheme() {
    try { return localStorage.getItem("fx-theme") || "light"; } catch (e) { return "light"; }
  }
  function setTheme(t) {
    document.documentElement.setAttribute("data-theme", t);
    try { localStorage.setItem("fx-theme", t); } catch (e) { /* ignore */ }
  }
  setTheme(getTheme());

  window.FX = window.FX || {};
  FX.icons = function () { if (window.lucide) { window.lucide.createIcons(); } };
  FX.money = function (n) {
    n = Number(n || 0);
    var whole = Math.round(n * 100) / 100;
    return "₹" + whole.toLocaleString("en-IN", { minimumFractionDigits: whole % 1 ? 2 : 0, maximumFractionDigits: 2 });
  };
  FX.csrf = function () {
    var m = document.cookie.match(/csrftoken=([^;]+)/);
    if (m) return m[1];
    var el = document.querySelector("input[name=csrfmiddlewaretoken]");
    return el ? el.value : "";
  };
  // Poll a URL and swap the HTML of a container (used by live orders & kitchen)
  FX.poll = function (url, target, ms, onSwap) {
    var el = document.querySelector(target);
    if (!el) return;
    setInterval(function () {
      if (document.hidden) return;
      fetch(url, { headers: { "x-requested-with": "fetch" }, credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.text() : null; })
        .then(function (html) {
          if (html === null) return;
          el.innerHTML = html;
          FX.icons();
          FX.applyCounts(el);
          if (onSwap) onSwap(el);
        })
        .catch(function () { /* offline: keep showing the last data */ });
    }, ms || 10000);
  };
  // Partials carry <div hidden data-counts='{"new":2,"nav:serve":1}'>: copy the
  // numbers into tab badges ([data-count-key]) and sidebar badges ([data-nav-count]).
  FX.applyCounts = function (root) {
    var holder = (root || document).querySelector("[data-counts]");
    if (!holder) return;
    var counts; try { counts = JSON.parse(holder.getAttribute("data-counts")); } catch (e) { return; }
    Object.keys(counts).forEach(function (k) {
      var n = Number(counts[k]) || 0;
      var sel = k.indexOf("nav:") === 0 ? '[data-nav-count="' + k.slice(4) + '"]' : '[data-count-key="' + k + '"]';
      document.querySelectorAll(sel).forEach(function (el) {
        el.textContent = n;
        if (el.hasAttribute("data-nav-count")) el.hidden = n === 0;
      });
    });
  };
  FX.beep = function () {
    try {
      var ctx = new (window.AudioContext || window.webkitAudioContext)();
      [0, 0.18].forEach(function (t) {
        var o = ctx.createOscillator(), g = ctx.createGain();
        o.type = "sine"; o.frequency.value = 880;
        g.gain.setValueAtTime(0.0001, ctx.currentTime + t);
        g.gain.exponentialRampToValueAtTime(0.25, ctx.currentTime + t + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + t + 0.15);
        o.connect(g); g.connect(ctx.destination); o.start(ctx.currentTime + t); o.stop(ctx.currentTime + t + 0.16);
      });
    } catch (e) { /* audio not allowed yet */ }
  };

  document.addEventListener("DOMContentLoaded", function () {
    FX.icons();

    document.querySelectorAll("[data-theme-toggle]").forEach(function (b) {
      b.addEventListener("click", function () {
        setTheme(document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark");
      });
    });

    var menuBtn = document.querySelector("[data-menu-toggle]");
    if (menuBtn) {
      menuBtn.addEventListener("click", function () { document.body.classList.toggle("nav-open"); });
      document.addEventListener("click", function (e) {
        if (document.body.classList.contains("nav-open") && !e.target.closest(".sidebar") && !e.target.closest("[data-menu-toggle]")) {
          document.body.classList.remove("nav-open");
        }
      });
    }

    // dropdowns: opening one closes any other that is open
    document.querySelectorAll("[data-dropdown]").forEach(function (dd) {
      var trigger = dd.querySelector("[data-dropdown-trigger]");
      if (!trigger) return;
      trigger.setAttribute("aria-expanded", "false");
      trigger.addEventListener("click", function (e) {
        e.stopPropagation();
        var willOpen = !dd.classList.contains("open");
        document.querySelectorAll("[data-dropdown].open").forEach(function (o) {
          o.classList.remove("open");
          var t = o.querySelector("[data-dropdown-trigger]"); if (t) t.setAttribute("aria-expanded", "false");
        });
        if (willOpen) { dd.classList.add("open"); trigger.setAttribute("aria-expanded", "true"); }
      });
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") document.querySelectorAll("[data-dropdown].open").forEach(function (o) { o.classList.remove("open"); });
    });

    // show / hide password on every password field
    var EYE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>';
    var EYE_OFF = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9.9 4.2A10 10 0 0 1 12 4c6.5 0 10 8 10 8a17 17 0 0 1-2.2 3.3M6.6 6.6C3.8 8.4 2 12 2 12s3.5 7 10 7a9.7 9.7 0 0 0 5.4-1.6"/><path d="M14.1 14.1A3 3 0 0 1 9.9 9.9M2 2l20 20"/></svg>';
    document.querySelectorAll('input[type="password"]').forEach(function (inp) {
      if (inp.closest(".pw-wrap") || inp.hasAttribute("data-no-eye")) return;
      var wrap = document.createElement("span"); wrap.className = "pw-wrap";
      inp.parentNode.insertBefore(wrap, inp); wrap.appendChild(inp);
      var b = document.createElement("button");
      b.type = "button"; b.className = "pw-eye"; b.innerHTML = EYE; b.setAttribute("aria-label", "Show password");
      b.addEventListener("click", function () {
        var show = inp.type === "password";
        inp.type = show ? "text" : "password";
        b.innerHTML = show ? EYE_OFF : EYE;
        b.setAttribute("aria-label", show ? "Hide password" : "Show password");
        inp.focus();
      });
      wrap.appendChild(b);
    });
    document.addEventListener("click", function (e) {
      document.querySelectorAll("[data-dropdown].open").forEach(function (dd) {
        if (!dd.contains(e.target)) dd.classList.remove("open");
      });
      document.querySelectorAll("details.tile-menu[open]").forEach(function (d) {
        if (!d.contains(e.target)) d.removeAttribute("open");
      });
    });

    // toasts
    document.querySelectorAll(".toast").forEach(function (t, i) {
      var close = function () { t.style.transition = "opacity .3s, transform .3s"; t.style.opacity = 0; t.style.transform = "translateY(-6px)"; setTimeout(function () { t.remove(); }, 320); };
      var x = t.querySelector(".x");
      if (x) x.addEventListener("click", close);
      setTimeout(close, 5200 + i * 600);
    });

    // modals: <button data-open="dialogId">
    document.addEventListener("click", function (e) {
      var opener = e.target.closest("[data-open]");
      if (opener) {
        var d = document.getElementById(opener.getAttribute("data-open"));
        if (d && d.showModal) { e.preventDefault(); d.showModal(); }
      }
      var closer = e.target.closest("[data-close]");
      if (closer) {
        var dlg = closer.closest("dialog");
        if (dlg) { e.preventDefault(); dlg.close(); }
      }
    });
    document.querySelectorAll("dialog.modal").forEach(function (d) {
      d.addEventListener("click", function (e) { if (e.target === d) d.close(); });
    });

    // confirmations: <form data-confirm="Are you sure?">
    document.addEventListener("submit", function (e) {
      var msg = e.target.getAttribute("data-confirm");
      if (msg && !window.confirm(msg)) { e.preventDefault(); }
    });

    // select-all checkboxes: <input type=checkbox data-check-all=".row-check">
    document.querySelectorAll("[data-check-all]").forEach(function (box) {
      box.addEventListener("change", function () {
        document.querySelectorAll(box.getAttribute("data-check-all")).forEach(function (c) {
          if (c.closest("tr") && c.closest("tr").style.display === "none") return;
          c.checked = box.checked;
        });
      });
    });

    // auto-submit selects: <select data-autosubmit>
    document.querySelectorAll("[data-autosubmit]").forEach(function (s) {
      s.addEventListener("change", function () { s.form.submit(); });
    });

    // copy buttons: <button data-copy="text">
    document.querySelectorAll("[data-copy]").forEach(function (b) {
      b.addEventListener("click", function () {
        var text = b.getAttribute("data-copy");
        if (navigator.clipboard) {
          navigator.clipboard.writeText(text).then(function () {
            var old = b.innerHTML; b.textContent = "Copied!"; setTimeout(function () { b.innerHTML = old; FX.icons(); }, 1400);
          });
        }
      });
    });

    // quick "jump to" search: filters the sidebar, Enter opens the first match, Ctrl/Cmd+K focuses
    var jump = document.querySelector("[data-jump]");
    if (jump) {
      var links = Array.prototype.slice.call(document.querySelectorAll("#sideNav .side-link"));
      var matches = function () {
        var q = jump.value.toLowerCase().trim();
        return links.filter(function (a) { return !q || (a.getAttribute("data-label") || a.textContent.toLowerCase()).indexOf(q) >= 0; });
      };
      jump.addEventListener("input", function () {
        var m = matches();
        links.forEach(function (a) { a.style.display = m.indexOf(a) >= 0 ? "" : "none"; });
        document.querySelectorAll("#sideNav .side-group").forEach(function (g) {
          var any = Array.prototype.some.call(g.querySelectorAll(".side-link"), function (a) { return a.style.display !== "none"; });
          g.style.display = any ? "" : "none";
        });
      });
      jump.addEventListener("keydown", function (e) {
        if (e.key === "Enter") { var m = matches(); if (m.length) { e.preventDefault(); window.location.href = m[0].href; } }
        if (e.key === "Escape") { jump.value = ""; jump.dispatchEvent(new Event("input")); jump.blur(); }
      });
      document.addEventListener("keydown", function (e) {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); jump.focus(); jump.select(); }
      });
    }

    // active sidebar link
    var path = window.location.pathname;
    var best = null;
    document.querySelectorAll(".side-link[href]").forEach(function (a) {
      var href = a.getAttribute("href");
      if (path === href || (href.length > 1 && path.indexOf(href) === 0)) {
        if (!best || href.length > best.getAttribute("href").length) best = a;
      }
    });
    if (best) best.classList.add("active");
  });
})();
