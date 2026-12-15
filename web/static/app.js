"use strict";
var Orkiestro = (function () {
  var STAGES = ["discovering", "resolving", "planning", "awaiting_approval", "executing", "proving", "completed"];

  // el(tag, class, text, ...children): all data goes through textContent.
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = String(text);
    for (var i = 3; i < arguments.length; i++) if (arguments[i]) e.appendChild(arguments[i]);
    return e;
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function $(id) { return document.getElementById(id); }
  function fmtDate(s) { return s ? String(s).replace("T", " ").slice(0, 16) : ""; }
  function daysLeft(due) {
    var d = Math.ceil((new Date(due) - new Date()) / 86400000);
    return isNaN(d) ? "" : (d >= 0 ? d + " days left" : (-d) + " days overdue");
  }
  function tokenFor(runId) { try { return localStorage.getItem("ork-token-" + runId) || ""; } catch (e) { return ""; } }
  function api(method, url, body, runId) {
    var opt = { method: method, headers: {} };
    if (runId) opt.headers["X-Run-Token"] = tokenFor(runId);
    if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
    return fetch(url, opt).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        return j;
      });
    });
  }
  var PROV = { rules: "rule", llm: "agent", prover: "prover" };
  function locLabel(it) {
    var m = /^file:(.*):(\d+)$/.exec(it.locator);
    return it.action === "redact_file_line" && m ? m[1] + " line " + m[2] : it.locator;
  }
  function pill(status) { return el("span", "pill s-" + status, status); }
  function subjectOf(ids) { return (ids && (ids.full_name ? ids.full_name + " <" + ids.email + ">" : ids.email)) || ""; }

  // ---------- signed report verification ----------
  // JSON.parse would turn 1.0 into 1 and print 1e-05 as 0.00001, so numbers are kept as their raw
  // source text. The server emits Python's float repr, which is exactly what the signer hashed.
  function parseRaw(text) {
    var i = 0;
    function ws() { while (i < text.length && " \t\n\r".indexOf(text[i]) >= 0) i++; }
    function val() {
      ws();
      var c = text[i];
      if (c === "{") {
        var o = {}; i++; ws();
        if (text[i] === "}") { i++; return o; }
        for (;;) {
          ws(); var k = str(); ws(); i++;  // colon
          o[k] = val(); ws();
          if (text[i++] === "}") return o;
        }
      }
      if (c === "[") {
        var a = []; i++; ws();
        if (text[i] === "]") { i++; return a; }
        for (;;) { a.push(val()); ws(); if (text[i++] === "]") return a; }
      }
      if (c === '"') return str();
      var m = /^-?\d+(\.\d+)?([eE][+-]?\d+)?/.exec(text.slice(i, i + 40));
      if (m) { i += m[0].length; return { raw: m[0] }; }
      var w = /^(true|false|null)/.exec(text.slice(i, i + 5));
      if (!w) throw new Error("bad JSON at " + i);
      i += w[0].length;
      return w[0] === "true" ? true : (w[0] === "false" ? false : null);
    }
    function str() {
      var st = i; i++;
      while (text[i] !== '"') i += text[i] === "\\" ? 2 : 1;
      i++;
      return JSON.parse(text.slice(st, i));
    }
    return val();
  }
  // Same output as Python json.dumps(v, sort_keys=True, separators=(",", ":")) with ensure_ascii.
  var SHORT = { 8: "\\b", 9: "\\t", 10: "\\n", 12: "\\f", 13: "\\r", 34: '\\"', 92: "\\\\" };
  function pyStr(s) {
    var out = '"';
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      if (SHORT[c]) out += SHORT[c];
      else if (c < 32 || c > 126) out += "\\u" + ("0000" + c.toString(16)).slice(-4);
      else out += s[i];
    }
    return out + '"';
  }
  function codepointCmp(a, b) {
    var x = Array.from(a), y = Array.from(b);
    for (var i = 0; i < Math.min(x.length, y.length); i++) {
      var d = x[i].codePointAt(0) - y[i].codePointAt(0);
      if (d) return d;
    }
    return x.length - y.length;
  }
  function canon(v, skipKey) {
    if (v === null) return "null";
    if (v === true || v === false) return String(v);
    if (typeof v === "string") return pyStr(v);
    if (Array.isArray(v)) return "[" + v.map(function (x) { return canon(x); }).join(",") + "]";
    if (v.raw !== undefined) return v.raw;
    return "{" + Object.keys(v).filter(function (k) { return k !== skipKey; }).sort(codepointCmp)
      .map(function (k) { return pyStr(k) + ":" + canon(v[k]); }).join(",") + "}";
  }
  function b64(s) { return Uint8Array.from(atob(s), function (c) { return c.charCodeAt(0); }); }
  function hex(buf) { return Array.from(new Uint8Array(buf)).map(function (b) { return ("0" + b.toString(16)).slice(-2); }).join(""); }
  function verifyReport(report, trustedKey) {
    // trustedKey comes from /api/public-key; the key embedded in the report is never trusted by itself
    var sig = report.signature;
    if (!trustedKey || sig.public_key !== trustedKey) return Promise.resolve(false);
    var data = new TextEncoder().encode(canon(report, "signature"));
    return crypto.subtle.digest("SHA-256", data).then(function (d) {
      if (hex(d) !== sig.signed_sha256) return false;
      return crypto.subtle.importKey("raw", b64(trustedKey), { name: "Ed25519" }, false, ["verify"])
        .then(function (k) { return crypto.subtle.verify({ name: "Ed25519" }, k, b64(sig.signature), data); });
    });
  }
  function signaturePanel(r, runId) {
    var sg = r.signature, box = el("div", "sigpanel");
    var fp = el("span", "mono", "...");
    box.appendChild(el("h3", null, "Signed report"));
    box.appendChild(el("div", "small", null, el("span", "label", "algorithm  "), el("span", "mono", sg.alg)));
    box.appendChild(el("div", "small", null, el("span", "label", "public key sha256  "), fp));
    box.appendChild(el("div", "small", null, el("span", "label", "signed_sha256  "), el("span", "mono wrap", sg.signed_sha256)));
    if (window.crypto && crypto.subtle) {
      crypto.subtle.digest("SHA-256", b64(sg.public_key)).then(function (d) { fp.textContent = hex(d).slice(0, 16); });
    }
    var res = el("div", "sig-result");
    res.id = "sig-result";
    var vb = el("button", "primary", "Verify in browser"); vb.id = "verify-btn";
    var db = el("button", null, "Download report JSON"); db.id = "download-btn";
    vb.addEventListener("click", function () {
      res.className = "sig-result"; res.textContent = "verifying...";
      Promise.all([
        fetch("/api/runs/" + encodeURIComponent(r.run_id)).then(function (x) { return x.text(); }),
        fetch("/api/public-key").then(function (x) { return x.json(); })
      ]).then(function (got) {
        return verifyReport(parseRaw(got[0]).report, got[1].public_key);
      }).then(function (ok) {
        res.className = "sig-result " + (ok ? "ok" : "bad");
        res.textContent = ok ? "Signature valid (server key)" : "Signature INVALID or not signed by this server's key";
      }).catch(function (e) {
        res.className = "sig-result";
        res.textContent = (e && e.name === "NotSupportedError") || !(window.crypto && crypto.subtle)
          ? "Browser cannot verify; use python -m orkiestro.verify" : "Verification error: " + e.message;
      });
    });
    db.addEventListener("click", function () {
      fetch("/api/runs/" + encodeURIComponent(r.run_id)).then(function (x) { return x.text(); }).then(function (t) {
        var blob = new Blob([canon(parseRaw(t).report)], { type: "application/json" });
        var a = el("a"); a.href = URL.createObjectURL(blob); a.download = "report-" + r.run_id + ".json";
        document.body.appendChild(a); a.click(); a.remove();
      });
    });
    box.appendChild(el("div", "row", null, vb, db));
    box.appendChild(res);
    return box;
  }

  // ---------- index ----------
  function initIndex() {
    function load() {
      api("GET", "/api/requests").then(function (rows) {
        var tb = document.querySelector("#req-table tbody");
        clear(tb);
        if (!rows.length) { tb.appendChild(el("tr", null, null, el("td", "muted", "No requests yet"))); }
        rows.forEach(function (r) {
          var a = el("a", null, r.subject_label); a.href = "/runs/" + encodeURIComponent(r.run_id);
          tb.appendChild(el("tr", null, null, el("td", null, null, a), el("td", null, r.regime),
            el("td", "mono", fmtDate(r.received_at)),
            el("td", "mono", fmtDate(r.due_at) + "  (" + daysLeft(r.due_at) + ")"),
            el("td", null, null, pill(r.status))));
        });
      }).catch(function (e) { $("form-error").textContent = e.message; });
    }
    $("new-form").addEventListener("submit", function (ev) {
      ev.preventDefault();
      var f = ev.target, ids = { email: f.email.value.trim() };
      if (f.full_name.value.trim()) ids.full_name = f.full_name.value.trim();
      if (f.phone.value.trim()) ids.phone = f.phone.value.trim();
      api("POST", "/api/requests", { identifiers: ids, regime: f.regime.value }).then(function (r) {
        try { localStorage.setItem("ork-token-" + r.run_id, r.token); } catch (e) { /* approval then needs the same tab */ }
        location.href = "/runs/" + encodeURIComponent(r.run_id);
      }).catch(function (e) { $("form-error").textContent = e.message; });
    });
    $("reset-btn").addEventListener("click", function () {
      $("reset-msg").textContent = "resetting...";
      api("POST", "/api/demo/reset").then(function () { $("reset-msg").textContent = "demo data reset"; load(); })
        .catch(function (e) { $("reset-msg").textContent = e.message; });
    });
    load();
  }

  // ---------- run ----------
  function initRun(runId) {
    var seen = {}, run = null, es = null, finished = false;
    var enc = encodeURIComponent(runId);

    function refresh() {
      return api("GET", "/api/runs/" + enc).then(function (r) { run = r; render(); }).catch(function (e) {
        var b = $("error-box"); b.hidden = false; b.textContent = "Load failed: " + e.message;
      });
    }
    function connect() {
      es = new EventSource("/api/runs/" + enc + "/events");
      es.addEventListener("step", function (ev) { addStep(JSON.parse(ev.data)); });
      es.addEventListener("status", function () { refresh(); });
      es.addEventListener("done", function () { finished = true; es.close(); refresh(); });
      es.onerror = function () {
        if (finished) return;
        es.close();
        setTimeout(function () { if (!finished) connect(); }, 1500);  // replay is de-duplicated by seq
      };
    }

    // trace
    function addStep(s) {
      if (seen[s.seq]) return;
      seen[s.seq] = true;
      var box = $("trace");
      var row = el("div", "step k-" + s.kind);
      var head = el("div", "step-head");
      head.appendChild(el("span", "seq mono", s.seq));
      head.appendChild(el("span", "agent", s.agent));
      var veto = s.kind === "guardrail" && String(s.summary).indexOf("veto:") === 0;
      head.appendChild(el("span", "badge b-" + s.kind + (veto ? " b-veto" : ""), s.kind === "guardrail" ? (veto ? "VETOED" : "BLOCKED") : s.kind));
      head.appendChild(el("span", "summary", s.summary));
      var m = [];
      if (s.tokens_in || s.tokens_out) m.push(s.tokens_in + "/" + s.tokens_out + " tok");
      if (s.cost_usd) m.push("$" + s.cost_usd.toFixed(5));
      if (s.latency_ms) m.push(s.latency_ms + " ms");
      if (m.length) head.appendChild(el("span", "meta mono", m.join("  ")));
      var detail = el("div", "step-detail", null);
      detail.hidden = true;
      detail.appendChild(el("div", "label", "input"));
      detail.appendChild(el("pre", "mono", JSON.stringify(s.input, null, 2)));
      detail.appendChild(el("div", "label", "output"));
      detail.appendChild(el("pre", "mono", JSON.stringify(s.output, null, 2)));
      head.addEventListener("click", function () { detail.hidden = !detail.hidden; row.classList.toggle("open", !detail.hidden); });
      row.appendChild(head); row.appendChild(detail);
      var atBottom = window.innerHeight + window.scrollY >= document.body.scrollHeight - 80;
      box.appendChild(row);
      if (atBottom) row.scrollIntoView({ block: "nearest" });
    }

    function render() {
      $("h-subject").textContent = subjectOf(run.identifiers);
      $("h-regime").textContent = run.regime;
      $("h-due").textContent = fmtDate(run.due_at) + " (" + daysLeft(run.due_at) + ")";
      var st = $("h-status"); st.className = "pill s-" + run.status; st.textContent = run.status;
      renderPipeline(); renderTotals(); renderError(); renderHits(); renderPlan(); renderReport();
    }
    function renderPipeline() {
      var p = $("pipeline"); clear(p);
      var idx = STAGES.indexOf(run.status);
      STAGES.forEach(function (s, i) {
        var cls = "stage" + (i === idx ? " current" : (idx > i || run.status === "completed" ? " past" : ""));
        var label = s.replace("_", " ") + (i === idx && run.round > 1 ? "  (round " + run.round + ")" : "");
        p.appendChild(el("div", cls, label));
      });
      if (idx < 0) p.appendChild(el("div", "stage current terminal", run.status));
    }
    function renderTotals() {
      var t = run.totals || {}, b = $("totals"); clear(b);
      [["LLM calls", t.llm_calls], ["Tool calls", t.tool_calls],
       ["Tokens", (t.tokens_in || 0) + (t.tokens_out || 0) + " (" + (t.tokens_in || 0) + " in / " + (t.tokens_out || 0) + " out)"],
       ["Cost", "$" + (t.cost_usd || 0).toFixed(4)], ["Latency", ((t.latency_ms || 0) / 1000).toFixed(1) + " s"]
      ].forEach(function (x) { b.appendChild(el("div", "tot", null, el("span", "label", x[0]), el("span", "mono", x[1] || 0))); });
    }
    function renderError() {
      var b = $("error-box");
      b.hidden = !run.error;
      if (run.error) b.textContent = "Run " + run.status + ": " + (typeof run.error === "string" ? run.error : JSON.stringify(run.error));
    }
    function hitRow(h) {
      var r = el("div", "hit h-" + (h.verdict || "none"));
      r.appendChild(el("div", "hit-top", null, el("span", "mono loc", h.locator),
        el("span", "conf mono", h.confidence != null ? Math.round(h.confidence * 100) + "%" : ""),
        el("span", "prov p-" + (h.found_by || "none"), PROV[h.found_by] || ""),
        el("span", "by", h.decided_by || "")));
      r.appendChild(el("div", "mono small", "path: " + h.path + "   value: " + h.matched_value));
      if (h.verdict === "uncertain") r.appendChild(el("div", "flag", "Uncertain: needs human review"));
      if (h.evidence && h.evidence.length) r.appendChild(el("div", "small muted", "evidence: " + h.evidence.join("; ")));
      return r;
    }
    function renderHits() {
      var box = $("hits"); clear(box);
      var hits = run.hits || [];
      if (!hits.length) { box.appendChild(el("div", "muted", "No hits yet")); return; }
      var stores = {}, decoys = [], cnt = { rules: 0, llm: 0, prover: 0 };
      hits.forEach(function (h) { if (cnt[h.found_by] !== undefined) cnt[h.found_by]++; });
      box.appendChild(el("div", "prov-sum", cnt.rules + " found by deterministic sweeps, " + cnt.llm +
        " by the Discovery agent" + (cnt.prover ? ", " + cnt.prover + " by the Prover" : "")));
      hits.forEach(function (h) {
        if (h.verdict === "decoy") { decoys.push(h); return; }
        var key = h.locator.indexOf("file:") === 0 ? "Export files" : h.locator.split(":").slice(0, 2).join(":");
        (stores[key] = stores[key] || []).push(h);
      });
      Object.keys(stores).forEach(function (k) {
        box.appendChild(el("h3", k === "Export files" ? null : "mono", k + "  (" + stores[k].length + ")"));
        stores[k].forEach(function (h) { box.appendChild(hitRow(h)); });
      });
      if (decoys.length) {
        box.appendChild(el("h3", "decoy-title", "Left untouched (different person)"));
        decoys.forEach(function (h) { box.appendChild(hitRow(h)); });
      }
    }
    function renderPlan() {
      var card = $("plan-card"), box = $("plan"); clear(box);
      var p = run.plan; card.hidden = !p;
      if (!p) return;
      var waiting = run.status === "awaiting_approval" && !p.approved;
      if (waiting) box.appendChild(el("div", "banner dry", "Dry run: nothing has been changed yet"));
      var tbl = el("table", "grid");
      tbl.appendChild(el("thead", null, null, el("tr", null, null, el("th", null, "Action"), el("th", null, "Locator"),
        el("th", null, "Columns"), el("th", null, "Reason"), el("th", null, "By"), el("th", null, "Status"))));
      var tb = el("tbody");
      p.items.forEach(function (it) {
        tb.appendChild(el("tr", null, null, el("td", "mono act-" + it.action, it.action), el("td", "mono", locLabel(it)),
          el("td", "mono", (it.columns || []).join(", ")), el("td", null, it.reason), el("td", null, it.added_by), el("td", null, it.status)));
      });
      tbl.appendChild(tb); box.appendChild(tbl);
      if (p.approved) {
        box.appendChild(el("div", "banner ok", "Approved by " + p.approved_by + " at " + fmtDate(p.approved_at) + ".  plan_sha256 " + String(p.plan_sha256).slice(0, 12)));
      } else if (waiting) {
        if (!tokenFor(run.run_id)) {
          box.appendChild(el("div", "banner", "Only the browser that created this request can approve or reject its plan."));
          return;
        }
        var by = el("input"); by.placeholder = "approved_by (name or email)";
        var ok = el("button", "primary", "Approve");
        var reason = el("input"); reason.placeholder = "reason for rejecting";
        var no = el("button", "danger", "Reject");
        var msg = el("div", "err-text");
        ok.addEventListener("click", function () {
          if (!by.value.trim()) { msg.textContent = "approved_by is required"; return; }
          ok.disabled = no.disabled = true;
          api("POST", "/api/plans/" + encodeURIComponent(p.plan_id) + "/approve", { approved_by: by.value.trim() }, run.run_id)
            .then(refresh).catch(function (e) { msg.textContent = e.message; ok.disabled = no.disabled = false; });
        });
        no.addEventListener("click", function () {
          if (!reason.value.trim()) { msg.textContent = "A reason is required to reject"; return; }
          ok.disabled = no.disabled = true;
          api("POST", "/api/plans/" + encodeURIComponent(p.plan_id) + "/reject", { reason: reason.value.trim() }, run.run_id)
            .then(refresh).catch(function (e) { msg.textContent = e.message; ok.disabled = no.disabled = false; });
        });
        box.appendChild(el("div", "row", null, by, ok));
        box.appendChild(el("div", "row", null, reason, no));
        box.appendChild(msg);
      }
    }
    function renderReport() {
      var card = $("report-card"), box = $("report"); clear(box);
      var r = run.report; card.hidden = !r;
      if (!r) return;
      var sm = el("div", "totals");
      Object.keys(r.summary).forEach(function (k) {
        sm.appendChild(el("div", "tot", null, el("span", "label", k.replace("_", " ")), el("span", "mono", r.summary[k])));
      });
      box.appendChild(sm);
      var n = (r.residuals || []).length;
      var res = el("div", "banner " + (n ? "bad" : "ok big-banner"), n + " residual copies found on re-scan");
      box.appendChild(res);
      r.residuals.forEach(function (x) { box.appendChild(el("div", "mono small", x.locator + "  " + x.matched_value)); });
      box.appendChild(el("h3", null, "Actions"));
      r.items.forEach(function (it) {
        box.appendChild(el("div", "rep-item", null, el("span", "mono", it.action + "  " + locLabel(it)),
          el("div", "small muted", it.status + ": " + it.reason)));
      });
      box.appendChild(el("h3", "decoy-title", "Decoys untouched"));
      r.decoys.forEach(function (d) {
        box.appendChild(el("div", "rep-item", null, el("span", "mono", d.locator), el("div", "small muted", (d.evidence || []).join("; "))));
      });
      if (r.signature) box.appendChild(signaturePanel(r));
      box.appendChild(el("div", "small mono", "Total cost $" + (r.totals.cost_usd || 0).toFixed(4) + "   latency " + ((r.totals.latency_ms || 0) / 1000).toFixed(1) + " s   completed " + fmtDate(r.completed_at)));
    }

    refresh().then(connect);
  }

  return { initIndex: initIndex, initRun: initRun, _canon: canon, _parseRaw: parseRaw };
})();
