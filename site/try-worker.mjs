/*
 * Module Web Worker of the in-browser checker (started by try.js).
 *
 * Loads Pyodide and its packages from this site (pyodide/, checked by Pyodide against the
 * SHA-256 digests in pyodide-lock.json), installs the wheels listed in try.json after the
 * browser has checked their integrity, and audits each deck it receives with
 * hulansiao.browser.audit_pptx. Every URL is resolved against this script's own URL.
 *
 * In:  {type: "audit", id, name, data: ArrayBuffer, pyodide: {url, packages}, wheels: [...]}
 * Out: {type: "progress", id, stage, fraction}
 *      {type: "result", id, json, html, markdown}
 *      {type: "error", id, code, message}
 */

const WHEEL_DIR = "/tmp/hulansiao-wheels";

let runtime = null;

function post(message) {
  self.postMessage(message);
}

function lastLine(text) {
  const lines = String(text).trim().split("\n");
  return lines[lines.length - 1].trim();
}

async function fetchWheel(wheel) {
  const response = await fetch(new URL(wheel.url, self.location.href), {
    // A new deployment can replace a wheel without changing its versioned filename.
    cache: "no-cache",
    integrity: wheel.integrity,
    credentials: "same-origin"
  });
  if (!response.ok) {
    throw new Error(wheel.url + ": HTTP " + response.status);
  }
  return new Uint8Array(await response.arrayBuffer());
}

async function boot(request, progress) {
  progress("runtime");
  const indexURL = new URL(request.pyodide.url, self.location.href).href;
  const { loadPyodide } = await import(new URL("pyodide.mjs", indexURL).href);
  const pyodide = await loadPyodide({ indexURL: indexURL });

  progress("packages");
  await pyodide.loadPackage(request.pyodide.packages, {
    messageCallback: function () {},
    errorCallback: function (message) {
      console.error(message);
    }
  });

  progress("install");
  pyodide.FS.mkdirTree(WHEEL_DIR);
  const paths = [];
  for (const wheel of request.wheels) {
    const path = WHEEL_DIR + "/" + wheel.name;
    pyodide.FS.writeFile(path, await fetchWheel(wheel));
    paths.push("emfs:" + path);
  }
  const micropip = pyodide.pyimport("micropip");
  try {
    await micropip.install.callKwargs(paths, { deps: false });
  } finally {
    micropip.destroy();
  }
  return { pyodide: pyodide, browser: pyodide.pyimport("hulansiao.browser") };
}

function audit(checker, request, progress) {
  let data = null;
  let result = null;
  try {
    data = checker.pyodide.toPy(new Uint8Array(request.data));
    result = checker.browser.audit_pptx.callKwargs(data, request.name, {
      progress: function (stage, fraction) {
        progress(stage, typeof fraction === "number" ? fraction : null);
      }
    });
    const out = result.toJs({ dict_converter: Object.fromEntries });
    if (out.status === "ok") {
      post({ type: "result", id: request.id, json: out.json, suggestions: out.suggestions, html: out.html, markdown: out.markdown });
    } else {
      const hint = out.hint ? " " + out.hint : "";
      post({ type: "error", id: request.id, code: out.code, message: out.message + hint });
    }
  } catch (error) {
    console.error(error);
    post({ type: "error", id: request.id, code: "internal", message: lastLine(error && error.message) });
  } finally {
    if (data) {
      data.destroy();
    }
    if (result) {
      result.destroy();
    }
  }
}

self.addEventListener("message", async function (event) {
  const request = event.data || {};
  if (request.type !== "audit") {
    return;
  }
  function progress(stage, fraction) {
    post({ type: "progress", id: request.id, stage: stage, fraction: fraction === undefined ? null : fraction });
  }
  let checker;
  try {
    if (!runtime) {
      runtime = boot(request, progress);
    }
    checker = await runtime;
  } catch (error) {
    runtime = null;
    post({ type: "error", id: request.id, code: "runtime", message: lastLine(error && error.message) });
    return;
  }
  audit(checker, request, progress);
});
