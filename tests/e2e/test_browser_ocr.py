"""Exercise Pages OCR in Chromium with all HTTP requests intercepted before network I/O."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, Route, sync_playwright

pytestmark = pytest.mark.browser
BASE = "https://pages.invalid/hulansiao/"
SITE = Path(__file__).resolve().parents[2] / "site"
MAKE_IMAGE = """
async (type) => {
    const canvas = document.createElement("canvas");
    canvas.width = 940;
    canvas.height = 122;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "white";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = "black";
    ctx.font = "52px Arial, sans-serif";
    ctx.fillText("12 of 50 participants (60%)", 36, 80);
    const blob = await new Promise(r => canvas.toBlob(r, type, 0.95));
    return new File([blob], "test." + type.split("/")[1], {type});
}
"""


@pytest.fixture(scope="module")
def chromium() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def page(chromium: Browser) -> Iterator[Page]:
    context = chromium.new_context()
    requests: list[str] = []

    def assets(route: Route) -> None:
        name = route.request.url.removeprefix(BASE)
        if route.request.method == "GET":
            if name == "":
                route.fulfill(content_type="text/html", body='<script src="ocr.js"></script>')
                return
            if name == "ocr.js":
                route.fulfill(path=SITE / name, content_type="text/javascript")
                return
            if name.startswith("ocr/") and "HULANSIAO_SITE_DIR" in os.environ:
                root = Path(os.environ["HULANSIAO_SITE_DIR"]) / "ocr"
                if (root / Path(name).name).is_file():
                    route.fulfill(path=root / Path(name).name)
                    return
        requests.append(route.request.url)
        route.abort()

    context.route("**/*", assets)
    tab = context.new_page()
    tab.goto(BASE)
    tab.evaluate(f"() => {{ window.makeImage = {MAKE_IMAGE} }}")
    yield tab
    context.close()
    assert not requests


def test_invalid_dimensions_and_formats_before_decode(page: Page) -> None:
    results = page.evaluate(
        """async () => {
          let decoded = 0;
          window.createImageBitmap = () => { decoded++; throw Error(); };
          const png = [137,80,78,71,13,10,26,10,0,0,0,13,73,72,68,82];
          const inputs = [
            [...png,0,0,32,1,0,0,0,1],
            [...png,0,0,16,0,0,0,16,0],
            [255,216,255,192,0,17,8,0,1,32,1],
            [82,73,70,70,22,0,0,0,87,69,66,80,86,80,56,88,10,0,0,0,0,0,0,0,0,32],
            [255,216,255,192,0,240],
            [60,115,118,103]
          ];
          const files = inputs.map(bytes =>
            new File([Uint8Array.from([...bytes, ...Array(30 - bytes.length).fill(0)])], 'x.png'));
          files.push({size: 15 * 1024 * 1024 + 1});
          const errors = [];
          for (const file of files) {
            try { await hulansiaoOCR.recognize(file); }
            catch (e) { errors.push(e.code); }
          }
          return [decoded, errors];
        }"""
    )
    assert results == [0, ["ocr_limit"] * 4 + ["ocr_invalid"] * 2 + ["ocr_limit"]]


def test_worker_cleanup_on_every_exit(page: Page) -> None:
    results = page.evaluate(
        """async () => {
          const file = await makeImage("image/png");
          const exits = [];
          for (const mode of ["success", "error", "cancel", "timeout"]) {
            let terminated = 0, timeout;
            const schedule = window.setTimeout;
            window.setTimeout = callback => { timeout = callback; };
            window.Worker = class {
              terminate() { terminated++; }
              postMessage({action, jobId}) {
                if (mode === "cancel") return hulansiaoOCR.cancel();
                if (mode === "timeout") return timeout();
                if (mode === "error") return this.onerror({});
                this.onmessage({data: {jobId, status: "resolve", data: {text: " 營 收 12 "}}});
              }
            };
            const progress = [];
            const text = await hulansiaoOCR.recognize(file, x => progress.push(x)).catch(e=>e.code);
            window.setTimeout = schedule;
            exits.push([text, terminated, progress[0], progress.at(-1)]);
          }
          return exits;
        }"""
    )
    assert results == [
        ["營收 12", 1, 0, 1],
        ["ocr_failed", 1, 0, 0.1],
        ["ocr_cancelled", 1, 0, 0.1],
        ["ocr_timeout", 1, 0, 0.1],
    ]


def test_preview_scales_and_flattens_transparency(page: Page) -> None:
    preview = page.evaluate(
        """async () => {
          window.Worker = class {
            terminate() {}
            postMessage({jobId}) {
              this.onmessage({data: {jobId, status: "resolve", data: {text: ""}}});
            }
          };
          const full = document.createElement("canvas");
          full.width = 3000;
          full.height = 800;
          full.getContext("2d").fillRect(200, 200, 300, 300);
          const file = new File([await new Promise(r => full.toBlob(r))], "transparent.png");
          const canvas = document.createElement("canvas");
          await hulansiaoOCR.recognize(file, undefined, canvas);
          const pixel = p => [...canvas.getContext("2d").getImageData(p, p, 1, 1).data];
          return [canvas.width, canvas.height, pixel(0), pixel(150)];
        }"""
    )
    assert preview == [1500, 400, [255, 255, 255, 255], [0, 0, 0, 255]]


@pytest.mark.skipif("HULANSIAO_SITE_DIR" not in os.environ, reason="requires built Pages assets")
@pytest.mark.parametrize("mime", ["image/png", "image/jpeg", "image/webp"])
def test_built_worker_reads_screenshot(page: Page, mime: str) -> None:
    text = page.evaluate("async mime => hulansiaoOCR.recognize(await makeImage(mime))", mime)
    assert "12 of 50 participants (60%)" in text
