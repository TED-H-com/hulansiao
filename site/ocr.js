/* One local Tesseract worker per image. Scripts, WASM and both language packs live under
 * ocr/ in the built site. Reading the page itself starts no worker or model download. */
(function () {
  "use strict";

  const assets = new URL("ocr/", document.currentScript.src);
  const MAX_BYTES = 15 * 1024 * 1024;
  const MAX_SIDE = 8192;
  const MAX_PIXELS = 16000000;
  let active = null;

  function failure(code) {
    return Object.assign(new Error(code), { code });
  }

  function checkDimensions(w, h) {
    if (!w || !h) throw failure("ocr_invalid");
    if (w > MAX_SIDE || h > MAX_SIDE || w * h > MAX_PIXELS) throw failure("ocr_limit");
  }

  // Scan the segment lengths up to the first Start of Frame, skipping EXIF thumbnails.
  function checkJPEG(view) {
    let i = 2;
    while (i < view.byteLength && view.getUint8(i++) === 0xff) {
      while (view.getUint8(i) === 0xff) i++;
      const marker = view.getUint8(i++);
      if (marker === 0xda || marker === 0xd9) break;
      const length = view.getUint16(i);
      if (length < 2 || i + length > view.byteLength) break;
      if (marker === 0xc0 || marker === 0xc1 || marker === 0xc2) {
        if (length < 8) break;
        return checkDimensions(view.getUint16(i + 5), view.getUint16(i + 3));
      }
      i += length;
    }
    throw failure("ocr_invalid");
  }

  function checkPNG(view) {
    if (view.getUint32(4) !== 0x0d0a1a0a || view.getUint32(8) !== 13 ||
        view.getUint32(12) !== 0x49484452) throw failure("ocr_invalid");
    checkDimensions(view.getUint32(16), view.getUint32(20));
    for (let i = 33; i + 12 <= view.byteLength; i += view.getUint32(i) + 12) {
      const chunk = view.getUint32(i + 4);
      if (chunk === 0x6163544c) break; // acTL: animated PNG
      if (chunk === 0x49444154) return; // IDAT
    }
    throw failure("ocr_invalid");
  }

  function checkWebP(view) {
    if (view.getUint32(8) !== 0x57454250 || view.getUint32(4, true) + 8 !== view.byteLength) {
      throw failure("ocr_invalid");
    }
    // Extended WebP declares a canvas in VP8X. Check the compressed frame as well.
    for (let i = 12; i + 8 <= view.byteLength;) {
      const type = view.getUint32(i);
      const size = view.getUint32(i + 4, true);
      const p = i + 8;
      if (p + size > view.byteLength) break;
      if (type === 0x56503858) { // VP8X
        if (size !== 10 || (view.getUint8(p) & 2)) break; // animation
        checkDimensions((view.getUint32(p + 3, true) >>> 8) + 1,
                        (view.getUint32(p + 6, true) >>> 8) + 1);
      } else if (type === 0x5650384c) { // VP8L
        if (size < 5 || view.getUint8(p) !== 0x2f) break;
        const bits = view.getUint32(p + 1, true);
        return checkDimensions((bits & 0x3fff) + 1, ((bits >>> 14) & 0x3fff) + 1);
      } else if (type === 0x56503820) { // VP8
        if (size < 10 || (view.getUint32(p + 2) & 0xffffff) !== 0x9d012a) break;
        return checkDimensions(view.getUint16(p + 6, true) & 0x3fff,
                               view.getUint16(p + 8, true) & 0x3fff);
      }
      i = p + size + (size & 1);
    }
    throw failure("ocr_invalid");
  }

  // Validate the encoded dimensions before invoking the browser decoder. Flatten transparency
  // on white and honour EXIF orientation. Tesseract receives only the rasterised PNG.
  async function raster(file, signal, previewCanvas) {
    if (file.size > MAX_BYTES) throw failure("ocr_limit");
    if (file.size < 24) throw failure("ocr_invalid");
    const view = new DataView(await file.arrayBuffer());
    signal.throwIfAborted();
    try {
      if (view.getUint16(0) === 0xffd8) checkJPEG(view);
      else if (view.getUint32(0) === 0x89504e47) checkPNG(view);
      else if (view.getUint32(0) === 0x52494646) checkWebP(view);
      else throw failure("ocr_invalid");
    } catch (error) {
      if (error instanceof RangeError) throw failure("ocr_invalid");
      throw error;
    }
    const bitmap = await createImageBitmap(file).catch(() => { throw failure("ocr_invalid"); });
    const canvas = document.createElement("canvas");
    try {
      signal.throwIfAborted();
      checkDimensions(bitmap.width, bitmap.height);
      canvas.width = bitmap.width;
      canvas.height = bitmap.height;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "white";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(bitmap, 0, 0);
      const png = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
      signal.throwIfAborted();
      const bytes = new Uint8Array(await png.arrayBuffer());
      if (previewCanvas) {
        signal.throwIfAborted();
        const scale = Math.min(1, 1500 / Math.max(canvas.width, canvas.height));
        previewCanvas.width = Math.max(1, Math.round(canvas.width * scale));
        previewCanvas.height = Math.max(1, Math.round(canvas.height * scale));
        previewCanvas.getContext("2d").drawImage(canvas, 0, 0, previewCanvas.width, previewCanvas.height);
      }
      return bytes;
    } finally {
      bitmap.close();
      canvas.width = canvas.height = 0;
    }
  }

  // Speak the pinned Tesseract.js 7 worker protocol directly so a failed or cancelled
  // startup can also terminate the worker, even before createWorker() would resolve.
  function read(worker, image, onProgress) {
    const langs = "chi_tra+eng";
    const steps = [
      ["load", { options: { lstmOnly: true, corePath: new URL("tesseract-core-lstm.js", assets).href } }, 0.1],
      ["loadLanguage", { langs, options: { langPath: assets.href, cacheMethod: "none" } }, 0.25],
      ["initialize", { langs, oem: 1, config: {} }, 0.45],
      ["recognize", { image, options: { tessedit_pageseg_mode: "6" }, output: { text: true } }, 0.55],
    ];
    return new Promise((resolve, reject) => {
      let index = 0;
      let fraction = 0;
      function report(value) {
        fraction = Math.max(fraction, Math.min(value, 1));
        onProgress(fraction);
      }
      function send() {
        const [action, payload, start] = steps[index];
        report(start);
        worker.postMessage({ workerId: "ocr", jobId: index, action, payload },
                           action === "recognize" ? [image.buffer] : []);
      }
      worker.onerror = worker.onmessageerror = () => reject(failure("ocr_failed"));
      worker.onmessage = ({ data: { jobId, status, data } }) => {
        if (jobId !== index) return;
        try {
          if (status === "progress" && Number.isFinite(data.progress)) {
            const start = steps[index][2];
            const end = steps[index + 1]?.[2] ?? 1;
            report(start + (end - start) * data.progress);
          } else if (status === "resolve") {
            if (++index < steps.length) send();
            else resolve(data.text.trim().replace(/(\p{Script=Han})[ \t]+(?=\p{Script=Han})/gu, "$1"));
          } else if (status === "reject") reject(failure("ocr_failed"));
        } catch (error) {
          reject(error);
        }
      };
      send();
    });
  }

  function cancel() {
    active?.abort(failure("ocr_cancelled"));
  }

  async function recognize(file, onProgress = () => {}, previewCanvas) {
    cancel();
    const job = new AbortController();
    active = job;
    const { signal } = job;
    let worker;
    const timer = setTimeout(() => job.abort(failure("ocr_timeout")), 90000);
    const stopped = new Promise((_, reject) => {
      signal.addEventListener("abort", () => reject(signal.reason), { once: true });
    });
    try {
      onProgress(0);
      const image = await Promise.race([raster(file, signal, previewCanvas), stopped]);
      signal.throwIfAborted();
      worker = new Worker(new URL("worker.min.js", assets));
      const text = await Promise.race([read(worker, image, onProgress), stopped]);
      onProgress(1);
      return text;
    } catch (error) {
      if (typeof error?.code === "string" && error.code.startsWith("ocr_")) throw error;
      throw failure("ocr_failed");
    } finally {
      clearTimeout(timer);
      worker?.terminate();
      if (active === job) active = null;
    }
  }

  window.hulansiaoOCR = Object.freeze({ recognize, cancel });
})();
