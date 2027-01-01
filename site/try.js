/*
 * The in-browser checker behind "Try it in your browser".
 *
 * try.json (written by scripts/build_site.py) lists the Pyodide runtime, the Pyodide
 * packages and the wheels to install, each wheel with its SHA-256 integrity, or says
 * {"included": false} when the site was built without the checker. A module Web
 * Worker (try-worker.mjs) loads them from this site, never from a CDN, and runs
 * hulansiao.browser.audit_pptx on the deck. The deck is handed to the worker and stays in
 * this tab.
 *
 * window.HulansiaoTry.info()  -> Promise<{version, maxDeckBytes, downloadBytes}>
 * window.HulansiaoTry.audit(file, onProgress)
 *   -> Promise<{report, html, json, markdown}>; onProgress({stage, fraction}) where stage is
 *      runtime | packages | install | read | facts | checks | render and fraction is 0-1 or
 *      null. Rejects with an Error whose `code` is unsupported_target, too_large, unavailable,
 *      runtime, internal or an engine error code (input_error, limit_exceeded, ...), and
 *      whose `detail` is the underlying message.
 */
(function () {
  "use strict";

  const BOOT_STAGES = new Set(["runtime", "packages", "install"]);
  const ENGINE_STAGES = { "pptx.read": "read", "pdf.read": "read", "pptx.facts": "facts", "report.render": "render" };

  let manifestPromise = null;
  let worker = null;
  let nextId = 0;
  const pending = new Map();

  function failure(code, detail) {
    const error = new Error(detail || code);
    error.code = code;
    error.detail = detail || "";
    return error;
  }

  function isManifest(data) {
    return Boolean(
      data &&
        data.included === true &&
        Number.isFinite(data.max_deck_bytes) &&
        Number.isFinite(data.download_bytes) &&
        data.pyodide &&
        typeof data.pyodide.url === "string" &&
        Array.isArray(data.pyodide.packages) &&
        Array.isArray(data.wheels) &&
        data.wheels.every(function (wheel) {
          return wheel && typeof wheel.url === "string" && typeof wheel.integrity === "string";
        })
    );
  }

  function loadManifest() {
    if (typeof window.Worker !== "function" || typeof window.WebAssembly !== "object") {
      return Promise.reject(failure("unavailable", "this browser has no Web Workers or WebAssembly"));
    }
    if (!manifestPromise) {
      manifestPromise = window
        .fetch("try.json", { cache: "no-cache", headers: { Accept: "application/json" } })
        .then(function (response) {
          if (!response.ok) {
            throw failure("unavailable", "try.json: HTTP " + response.status);
          }
          return response.json();
        })
        .then(function (data) {
          if (data && data.included === false) {
            throw failure("unavailable", "this build of the site leaves out the in-browser checker");
          }
          if (!isManifest(data)) {
            throw failure("unavailable", "try.json does not describe the checker");
          }
          return data;
        });
      manifestPromise.catch(function () {
        manifestPromise = null; // let a later call try again
      });
    }
    return manifestPromise;
  }

  function coarseStage(stage) {
    const name = String(stage);
    if (BOOT_STAGES.has(name)) {
      return name;
    }
    return Object.prototype.hasOwnProperty.call(ENGINE_STAGES, name) ? ENGINE_STAGES[name] : "checks";
  }

  function settle(id, error, value) {
    const entry = pending.get(id);
    if (!entry) {
      return;
    }
    pending.delete(id);
    if (error) {
      entry.reject(error);
    } else {
      entry.resolve(value);
    }
  }

  function stopWorker(error) {
    if (worker) {
      worker.terminate();
      worker = null;
    }
    for (const id of Array.from(pending.keys())) {
      settle(id, error);
    }
  }

  function onMessage(event) {
    const message = event.data || {};
    const entry = pending.get(message.id);
    if (!entry) {
      return;
    }
    if (message.type === "progress") {
      const fraction = typeof message.fraction === "number" ? message.fraction : null;
      entry.onProgress({ stage: coarseStage(message.stage), fraction: fraction });
    } else if (message.type === "result") {
      let report, suggestions;
      try {
        report = JSON.parse(message.json);
        suggestions = JSON.parse(message.suggestions || "[]");
      } catch (_err) {
        settle(message.id, failure("internal", "the report JSON could not be parsed"));
        return;
      }
      settle(message.id, null, {
        report: report,
        suggestions: suggestions,
        html: message.html,
        json: message.json,
        markdown: message.markdown
      });
    } else if (message.type === "error") {
      const error = failure(String(message.code || "internal"), String(message.message || ""));
      if (error.code === "runtime") {
        stopWorker(error); // start from a clean runtime on the next attempt
      } else {
        settle(message.id, error);
      }
    }
  }

  function startWorker() {
    const instance = new Worker("try-worker.mjs", { type: "module", name: "hulansiao-checker" });
    instance.addEventListener("message", onMessage);
    instance.addEventListener("error", function (event) {
      stopWorker(failure("runtime", event.message || "the checker could not start"));
    });
    instance.addEventListener("messageerror", function () {
      stopWorker(failure("internal", "a message from the checker could not be read"));
    });
    return instance;
  }

  async function info() {
    const manifest = await loadManifest();
    return Object.freeze({
      version: String(manifest.version || ""),
      maxDeckBytes: manifest.max_deck_bytes,
      downloadBytes: manifest.download_bytes
    });
  }

  async function audit(file, onProgress) {
    const manifest = await loadManifest();
    const name = file?.name || "";
    if (/\.(?:ppt|doc|xls)$/i.test(name)) throw failure("legacy_office");
    const isText = /\.(?:txt|md|markdown|csv|tsv)$/i.test(name);
    if (!isText && !/\.(?:pptx|pdf|docx|xlsx)$/i.test(name)) {
      throw failure("unsupported_target");
    }
    if (isText && file.size > 1024 * 1024) throw failure("text_limit");
    if (file.size > manifest.max_deck_bytes) {
      throw failure("too_large", file.size + " bytes");
    }
    const data = await file.arrayBuffer();
    if (!worker) {
      worker = startWorker();
    }
    const id = (nextId += 1);
    return new Promise(function (resolve, reject) {
      pending.set(id, {
        resolve: resolve,
        reject: reject,
        onProgress: typeof onProgress === "function" ? onProgress : function () {}
      });
      worker.postMessage(
        {
          type: "audit",
          id: id,
          name: file.name,
          data: data,
          pyodide: manifest.pyodide,
          wheels: manifest.wheels
        },
        [data]
      );
    });
  }

  window.HulansiaoTry = Object.freeze({ info: info, audit: audit });
})();
