/* Tesseract prints the traditional Chinese model's legacy parameter warnings
 * to stderr even on success. Keep them visible at their stated severity. */
(function () {
  const stderr = console.error.bind(console);
  console.error = function (...args) {
    if (typeof args[0] === "string" && /^Warning: Parameter not found: [a-z_]+$/.test(args[0])) {
      console.warn(...args);
      return;
    }
    stderr(...args);
  };
})();
importScripts("worker.min.js");
